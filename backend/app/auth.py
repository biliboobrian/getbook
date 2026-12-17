"""Comptes utilisateurs : connexion par identifiant et mot de passe, session par cookie,
inscription uniquement sur invitation (lien à usage unique).

Le premier compte est créé avec un jeton d'administration (ADMIN_SETUP_TOKEN, sinon tiré au
hasard et écrit dans les logs) tant qu'aucun compte n'existe. Mots de passe hachés en scrypt,
jetons (sessions, invitations) gardés en base sous forme d'empreinte SHA-256 uniquement."""
import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from collections import deque

from pydantic import BaseModel, Field, field_validator

from .db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY,
    login      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password   TEXT NOT NULL,          -- scrypt$n$r$p$sel$empreinte
    is_admin   INTEGER NOT NULL DEFAULT 0,
    invited_by INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,       -- SHA-256 du jeton du cookie
    user_id    INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS invites (
    token      TEXT PRIMARY KEY,       -- SHA-256 du jeton du lien
    created_by INTEGER,                -- NULL : jeton d'administration du premier compte
    admin      INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    expires_at REAL,                   -- NULL : sans limite
    used_by    INTEGER,
    used_at    REAL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS invites_creator ON invites(created_by);
"""

COOKIE = "getbook_session"
SESSION_TTL = 180 * 24 * 3600
INVITE_TTL = 30 * 24 * 3600
LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$")
SCRYPT = (2 ** 14, 8, 1)  # n, r, p : ~16 Mo, quelques dizaines de ms


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str) -> str:
    n, r, p = SCRYPT
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(h)}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt),
                             n=int(n), r=int(r), p=int(p), dklen=32)
    except ValueError:
        return False
    return hmac.compare_digest(got, base64.b64decode(h))


# empreinte de comparaison quand l'identifiant n'existe pas (même durée de réponse)
_DUMMY = hash_password(secrets.token_hex(8))


class User(BaseModel):
    id: int
    login: str
    is_admin: bool


class Credentials(BaseModel):
    login: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class Registration(BaseModel):
    token: str = Field(min_length=10, max_length=100)
    login: str
    password: str = Field(min_length=8, max_length=128)
    password_confirm: str = Field(max_length=128)

    @field_validator("login")
    @classmethod
    def valid_login(cls, v: str) -> str:
        v = v.strip()
        if not LOGIN_RE.match(v):
            raise ValueError("3 à 32 caractères : lettres, chiffres, point, tiret ou souligné")
        return v


class InviteCheck(BaseModel):
    valid: bool
    admin: bool = False


class NewInvite(BaseModel):
    token: str
    path: str  # /inscription/<jeton>
    expires_at: float


class InviteInfo(BaseModel):
    created_at: float
    expires_at: float | None
    used_by: str | None = None
    used_at: float | None = None


class AuthError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


class Accounts:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.conn.executescript(SCHEMA)
        self._cache: dict[str, tuple[User, float]] = {}  # session → (compte, vérifié jusqu'à)
        self._failures: dict[str, deque[float]] = {}  # adresse IP → échecs de connexion récents

    # --- premier compte ---
    def _setup(self, token: str) -> bool:
        c = self.db.conn
        if c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            c.execute("DELETE FROM invites WHERE admin = 1 AND created_by IS NULL AND used_by IS NULL")
            return False
        c.execute("DELETE FROM invites WHERE admin = 1 AND created_by IS NULL AND used_by IS NULL")
        c.execute("INSERT INTO invites (token, created_by, admin, created_at) VALUES (?, NULL, 1, ?)",
                  (digest(token), time.time()))
        return True

    async def setup(self, token: str) -> bool:
        """Sans compte : le jeton donné devient le lien d'inscription de l'administrateur."""
        return await self.db.run(self._setup, token)

    # --- sessions ---
    def _new_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.conn.execute("INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                             (digest(token), user_id, now, now + SESSION_TTL))
        self.db.conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        return token

    def _session_user(self, token: str) -> User | None:
        now = time.time()
        row = self.db.conn.execute(
            "SELECT u.id, u.login, u.is_admin, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token = ? AND s.expires_at > ?", (digest(token), now)).fetchone()
        if not row:
            return None
        if row["expires_at"] - now < SESSION_TTL / 2:  # session prolongée tant qu'elle sert
            self.db.conn.execute("UPDATE sessions SET expires_at = ? WHERE token = ?",
                                 (now + SESSION_TTL, digest(token)))
        return User(id=row["id"], login=row["login"], is_admin=bool(row["is_admin"]))

    async def user(self, token: str | None) -> User | None:
        if not token or len(token) > 100:
            return None
        hit = self._cache.get(token)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        user = await self.db.run(self._session_user, token)
        if user:
            if len(self._cache) > 1000:
                self._cache.clear()
            self._cache[token] = (user, time.monotonic() + 60)
        else:
            self._cache.pop(token, None)
        return user

    async def logout(self, token: str | None) -> None:
        if token:
            self._cache.pop(token, None)
            await self.db.run(lambda: self.db.conn.execute("DELETE FROM sessions WHERE token = ?", (digest(token),)))

    # --- connexion ---
    def _throttled(self, ip: str) -> bool:
        now = time.monotonic()
        recent = self._failures.setdefault(ip, deque())
        while recent and recent[0] < now - 600:
            recent.popleft()
        return len(recent) >= 10

    async def login(self, creds: Credentials, ip: str) -> tuple[User, str]:
        if self._throttled(ip):
            raise AuthError(429, "Trop d'essais : réessayez dans quelques minutes")
        row = await self.db.run(lambda: self.db.conn.execute(
            "SELECT id, login, password, is_admin FROM users WHERE login = ?", (creds.login.strip(),)).fetchone())
        ok = await asyncio.to_thread(check_password, creds.password, row["password"] if row else _DUMMY)
        if not row or not ok:
            self._failures[ip].append(time.monotonic())
            await asyncio.sleep(0.5)
            raise AuthError(401, "Identifiant ou mot de passe incorrect")
        self._failures.pop(ip, None)
        token = await self.db.run(self._new_session, row["id"])
        return User(id=row["id"], login=row["login"], is_admin=bool(row["is_admin"])), token

    # --- invitations ---
    def _invite_row(self, token: str) -> sqlite3.Row | None:
        return self.db.conn.execute(
            "SELECT * FROM invites WHERE token = ? AND used_by IS NULL"
            " AND (expires_at IS NULL OR expires_at > ?)", (digest(token), time.time())).fetchone()

    async def check_invite(self, token: str) -> InviteCheck:
        row = await self.db.run(self._invite_row, token)
        return InviteCheck(valid=bool(row), admin=bool(row and row["admin"]))

    async def invite(self, user: User) -> NewInvite:
        token = secrets.token_urlsafe(24)
        now = time.time()
        await self.db.run(lambda: self.db.conn.execute(
            "INSERT INTO invites (token, created_by, admin, created_at, expires_at) VALUES (?, ?, 0, ?, ?)",
            (digest(token), user.id, now, now + INVITE_TTL)))
        return NewInvite(token=token, path=f"/inscription/{token}", expires_at=now + INVITE_TTL)

    async def invites(self, user: User) -> list[InviteInfo]:
        rows = await self.db.run(lambda: self.db.conn.execute(
            "SELECT i.created_at, i.expires_at, i.used_at, u.login AS used_by FROM invites i"
            " LEFT JOIN users u ON u.id = i.used_by WHERE i.created_by = ?"
            " ORDER BY i.created_at DESC LIMIT 50", (user.id,)).fetchall())
        return [InviteInfo(**dict(r)) for r in rows]

    # --- inscription ---
    def _register(self, reg: Registration, password_hash: str) -> tuple[User, str]:
        def work() -> tuple[User, str]:
            c = self.db.conn
            invite = self._invite_row(reg.token)
            if not invite:
                raise AuthError(410, "Ce lien d'invitation n'est plus valable (déjà utilisé ou expiré)")
            if c.execute("SELECT 1 FROM users WHERE login = ?", (reg.login,)).fetchone():
                raise AuthError(409, "Cet identifiant est déjà pris")
            now = time.time()
            uid = c.execute(
                "INSERT INTO users (login, password, is_admin, invited_by, created_at) VALUES (?, ?, ?, ?, ?)",
                (reg.login, password_hash, invite["admin"], invite["created_by"], now)).lastrowid
            c.execute("UPDATE invites SET used_by = ?, used_at = ? WHERE token = ?", (uid, now, invite["token"]))
            return User(id=uid, login=reg.login, is_admin=bool(invite["admin"])), self._new_session(uid)
        return self.db._tx(work)

    async def register(self, reg: Registration) -> tuple[User, str]:
        if reg.password != reg.password_confirm:
            raise AuthError(422, "Les mots de passe ne correspondent pas")
        password_hash = await asyncio.to_thread(hash_password, reg.password)
        return await self.db.run(self._register, reg, password_hash)

    def clear(self) -> None:
        """Supprime tous les comptes (tests)."""
        self._cache.clear()
        self._failures.clear()
        self.db.conn.executescript("DELETE FROM users; DELETE FROM sessions; DELETE FROM invites;")
