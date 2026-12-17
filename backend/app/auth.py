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
    created_at REAL NOT NULL,
    last_seen  REAL                    -- dernière utilisation de l'app (à 5 min près)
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


class UserInfo(BaseModel):
    id: int
    login: str
    is_admin: bool
    created_at: float
    last_seen: float | None
    invited_by: str | None
    sessions: int  # appareils connectés


class UserUpdate(BaseModel):
    is_admin: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)  # nouveau mot de passe


class AdminInvite(BaseModel):
    id: str  # empreinte du jeton (le jeton lui-même n'est pas gardé)
    created_by: str | None  # None : administration
    admin: bool
    created_at: float
    expires_at: float | None
    used_by: str | None
    used_at: float | None


class AuthError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


class Accounts:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.conn.executescript(SCHEMA)
        if "last_seen" not in {r["name"] for r in db.conn.execute("PRAGMA table_info(users)")}:
            db.conn.execute("ALTER TABLE users ADD COLUMN last_seen REAL")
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
            "SELECT u.id, u.login, u.is_admin, u.last_seen, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token = ? AND s.expires_at > ?", (digest(token), now)).fetchone()
        if not row:
            return None
        if (row["last_seen"] or 0) < now - 300:
            self.db.conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (now, row["id"]))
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

    async def invite(self, user: User | None, admin: bool = False) -> NewInvite:
        """Nouveau lien d'inscription à usage unique (user None : créé depuis l'administration)."""
        token = secrets.token_urlsafe(24)
        now = time.time()
        await self.db.run(lambda: self.db.conn.execute(
            "INSERT INTO invites (token, created_by, admin, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (digest(token), user.id if user else None, int(admin), now, now + INVITE_TTL)))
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

    # --- administration des comptes ---
    def _users(self) -> list[UserInfo]:
        rows = self.db.conn.execute(
            "SELECT u.id, u.login, u.is_admin, u.created_at, u.last_seen, i.login AS invited_by,"
            " (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id AND s.expires_at > ?) AS sessions"
            " FROM users u LEFT JOIN users i ON i.id = u.invited_by ORDER BY u.created_at", (time.time(),)).fetchall()
        return [UserInfo(**{**dict(r), "is_admin": bool(r["is_admin"])}) for r in rows]

    async def users(self) -> list[UserInfo]:
        return await self.db.run(self._users)

    def _admins_left(self, without: int) -> int:
        return self.db.conn.execute("SELECT COUNT(*) FROM users WHERE is_admin = 1 AND id != ?", (without,)).fetchone()[0]

    def _update_user(self, uid: int, change: UserUpdate, password_hash: str | None, actor: User | None) -> None:
        def work() -> None:
            c = self.db.conn
            row = c.execute("SELECT is_admin FROM users WHERE id = ?", (uid,)).fetchone()
            if not row:
                raise AuthError(404, "Compte inconnu")
            if change.is_admin is False and row["is_admin"]:
                if actor and actor.id == uid:
                    raise AuthError(409, "Vous ne pouvez pas retirer vos propres droits d'administration")
                if not self._admins_left(uid):
                    raise AuthError(409, "Il faut garder au moins un compte administrateur")
            if change.is_admin is not None:
                c.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(change.is_admin), uid))
            if password_hash:
                c.execute("UPDATE users SET password = ? WHERE id = ?", (password_hash, uid))
                c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))  # reconnexion obligatoire
        self.db._tx(work)
        self._cache.clear()

    async def update_user(self, uid: int, change: UserUpdate, actor: User | None) -> list[UserInfo]:
        password_hash = await asyncio.to_thread(hash_password, change.password) if change.password else None
        await self.db.run(self._update_user, uid, change, password_hash, actor)
        return await self.users()

    def _delete_user(self, uid: int, actor: User | None) -> None:
        def work() -> None:
            c = self.db.conn
            row = c.execute("SELECT is_admin FROM users WHERE id = ?", (uid,)).fetchone()
            if not row:
                raise AuthError(404, "Compte inconnu")
            if actor and actor.id == uid:
                raise AuthError(409, "Vous ne pouvez pas supprimer votre propre compte")
            if row["is_admin"] and not self._admins_left(uid):
                raise AuthError(409, "Il faut garder au moins un compte administrateur")
            c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            c.execute("DELETE FROM invites WHERE created_by = ? AND used_by IS NULL", (uid,))
            c.execute("DELETE FROM users WHERE id = ?", (uid,))
        self.db._tx(work)
        self._cache.clear()

    async def delete_user(self, uid: int, actor: User | None) -> None:
        await self.db.run(self._delete_user, uid, actor)

    async def all_invites(self) -> list[AdminInvite]:
        rows = await self.db.run(lambda: self.db.conn.execute(
            "SELECT i.token AS id, c.login AS created_by, i.admin, i.created_at, i.expires_at, u.login AS used_by,"
            " i.used_at FROM invites i LEFT JOIN users c ON c.id = i.created_by LEFT JOIN users u ON u.id = i.used_by"
            " WHERE NOT (i.created_by IS NULL AND i.admin = 1 AND i.used_by IS NULL)"  # jeton du premier compte
            " ORDER BY i.created_at DESC LIMIT 200").fetchall())
        return [AdminInvite(**{**dict(r), "admin": bool(r["admin"])}) for r in rows]

    async def revoke_invite(self, invite_id: str) -> bool:
        return await self.db.run(lambda: self.db.conn.execute(
            "DELETE FROM invites WHERE token = ? AND used_by IS NULL", (invite_id,)).rowcount > 0)

    def clear(self) -> None:
        """Supprime tous les comptes (tests)."""
        self._cache.clear()
        self._failures.clear()
        self.db.conn.executescript("DELETE FROM users; DELETE FROM sessions; DELETE FROM invites;")
