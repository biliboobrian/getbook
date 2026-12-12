"""Téléchargement (yt-dlp) des liens web dont la licence l'autorise : Creative Commons
ou domaine public, déclarés par la source (YouTube, Dailymotion, Vimeo, SoundCloud,
archive.org / LibriVox). Le fichier est préparé sur le serveur dans la meilleure qualité
audio disponible, puis proposé au téléchargement dans l'app.

Seuls ces sites sont acceptés (pas d'URL arbitraire) et un lien sans licence libre est
refusé, au contrôle comme au téléchargement."""
import asyncio
import hashlib
import logging
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from .db import Database

log = logging.getLogger("getbook.downloads")

MEDIA_HOSTS = ("youtube.com", "youtu.be", "dailymotion.com", "dai.ly", "vimeo.com",
               "soundcloud.com", "archive.org")
# Licence déclarée par la source (yt-dlp « license ») qui autorise la copie
FREE_LICENSE_MARKERS = ("creative commons", "creativecommons.org", "cc-by", "cc by", "cc0",
                        "public domain", "publicdomain", "domaine public", "no-rights-reserved")
CHECK_TTL = 7 * 24 * 3600
CHECK_ERROR_TTL = 15 * 60
MAX_ENTRIES = 300  # chapitres d'un livre audio (archive.org)

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_checks (
    url        TEXT PRIMARY KEY,
    data       TEXT NOT NULL,          -- MediaCheck (JSON)
    expires_at REAL NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS downloads (
    id          TEXT PRIMARY KEY,      -- empreinte de l'URL
    data        TEXT NOT NULL,         -- DownloadJob (JSON)
    accessed_at REAL NOT NULL
) WITHOUT ROWID;
"""


class MediaCheck(BaseModel):
    url: str
    allowed: bool
    license: str | None = None
    title: str | None = None
    uploader: str | None = None
    reason: str | None = None  # pourquoi le téléchargement n'est pas proposé


class DownloadJob(BaseModel):
    id: str
    url: str
    status: Literal["queued", "running", "done", "error"] = "queued"
    title: str | None = None
    license: str | None = None
    uploader: str | None = None
    progress: float | None = None  # 0..1
    filename: str | None = None
    size: int | None = None
    error: str | None = None


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")


def is_media_url(url: str) -> bool:
    parts = urlsplit(url)
    h = host(url)
    return parts.scheme in ("http", "https") and any(h == d or h.endswith("." + d) for d in MEDIA_HOSTS)


def is_free(license: str | None) -> bool:
    s = (license or "").lower()
    return any(m in s for m in FREE_LICENSE_MARKERS)


def job_id(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:20]


# ---------- appels yt-dlp (synchrones, exécutés dans un thread) ----------

def _base_options(cache_dir: Path) -> dict[str, Any]:
    return {
        "quiet": True, "no_warnings": True, "noprogress": True,
        "noplaylist": True,  # une vidéo de playlist YouTube = cette vidéo seule
        "cachedir": str(cache_dir), "socket_timeout": 30,
    }


def probe(url: str, cache_dir: Path) -> dict[str, Any]:
    """Métadonnées sans téléchargement (titre, licence, type)."""
    import yt_dlp

    opts = _base_options(cache_dir) | {"skip_download": True, "extract_flat": "in_playlist"}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "title": info.get("title"),
        "license": info.get("license"),
        "uploader": info.get("uploader") or info.get("channel") or info.get("playlist_uploader"),
        "playlist": info.get("_type") == "playlist",
        "extractor": info.get("extractor_key"),
    }


def fetch(url: str, target: Path, cache_dir: Path, max_bytes: int, on_progress) -> None:
    """Télécharge la meilleure piste audio (ou le fichier de chaque chapitre) dans target."""
    import yt_dlp

    def hook(d: dict) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            part = d["downloaded_bytes"] / total if total else None
            info = d.get("info_dict") or {}
            n, count = info.get("playlist_index"), info.get("n_entries")
            if n and count and part is not None:
                on_progress(((n - 1) + part) / count)
            elif part is not None:
                on_progress(part)

    opts = _base_options(cache_dir) | {
        "format": "bestaudio/best",  # meilleure qualité audio disponible, sans réencodage
        "outtmpl": str(target / "%(playlist_index&{:03d} - |)s%(title).120B.%(ext)s"),
        "windowsfilenames": False,
        "max_filesize": max_bytes,
        "playlistend": MAX_ENTRIES,
        "progress_hooks": [hook],
        "retries": 5, "fragment_retries": 5,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])


AUDIO_TYPES = {".webm": "audio/webm", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".opus": "audio/ogg",
               ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".zip": "application/zip"}


def media_type(path: Path) -> str | None:
    return AUDIO_TYPES.get(path.suffix.lower())


def _safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in " -_.,()'" else "_" for c in name).strip(" .")
    return (keep or "livre-audio")[:150]


class Downloader:
    def __init__(self, db: Database, directory: Path, max_bytes: int, max_total: int,
                 keep: int, concurrent: int = 1) -> None:
        self.db = db
        self.dir = directory
        self.cache_dir = directory / ".yt-dlp-cache"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.max_total = max_total
        self.keep = keep
        self.jobs: dict[str, DownloadJob] = {}  # téléchargements en cours (mémoire)
        self.tasks: set[asyncio.Task] = set()
        self.slots = asyncio.Semaphore(concurrent)
        self.check_locks: dict[str, asyncio.Lock] = {}
        db.conn.executescript(SCHEMA)
        # téléchargements interrompus par un redémarrage
        for row in db.conn.execute("SELECT data FROM downloads").fetchall():
            job = DownloadJob.model_validate_json(row[0])
            if job.status in ("queued", "running"):
                job.status, job.error = "error", "interrompu par un redémarrage du serveur"
                self._save_sync(job)

    # --- persistance ---
    def _save_sync(self, job: DownloadJob) -> None:
        self.db.conn.execute(
            "INSERT INTO downloads (id, data, accessed_at) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET data = excluded.data",
            (job.id, job.model_dump_json(), time.time()))

    async def _save(self, job: DownloadJob) -> None:
        await self.db.run(self._save_sync, job)

    async def get(self, jid: str) -> DownloadJob | None:
        if jid in self.jobs:
            return self.jobs[jid]

        def load() -> DownloadJob | None:
            row = self.db.conn.execute("SELECT data FROM downloads WHERE id = ?", (jid,)).fetchone()
            return DownloadJob.model_validate_json(row[0]) if row else None
        job = await self.db.run(load)
        if job and job.status == "done" and not (self.dir / job.id / (job.filename or "")).is_file():
            job.status, job.error = "error", "fichier supprimé (place disque), relancer le téléchargement"
        return job

    # --- licence ---
    async def check(self, url: str) -> MediaCheck:
        if not is_media_url(url):
            return MediaCheck(url=url, allowed=False, reason="site non pris en charge")
        lock = self.check_locks.setdefault(url, asyncio.Lock())
        async with lock:
            row = await self.db.run(lambda: self.db.conn.execute(
                "SELECT data, expires_at FROM media_checks WHERE url = ?", (url,)).fetchone())
            if row and row[1] > time.time():
                return MediaCheck.model_validate_json(row[0])
            ttl = CHECK_TTL
            try:
                meta = await asyncio.to_thread(probe, url, self.cache_dir)
            except Exception as exc:  # vidéo supprimée, site en panne…
                log.info("Contrôle %s : %r", url, exc)
                result = MediaCheck(url=url, allowed=False, reason="contenu inaccessible")
                ttl = CHECK_ERROR_TTL
            else:
                free = is_free(meta["license"])
                if meta["playlist"] and meta["extractor"] != "ArchiveOrg":
                    free, reason = False, "liste de lecture non prise en charge"
                else:
                    reason = None if free else "pas de licence libre (Creative Commons / domaine public)"
                result = MediaCheck(url=url, allowed=free, license=meta["license"], title=meta["title"],
                                    uploader=meta["uploader"], reason=reason)
            await self.db.run(lambda: self.db.conn.execute(
                "INSERT OR REPLACE INTO media_checks (url, data, expires_at) VALUES (?, ?, ?)",
                (url, result.model_dump_json(), time.time() + ttl)))
            return result

    # --- téléchargement ---
    async def start(self, url: str) -> DownloadJob:
        check = await self.check(url)
        if not check.allowed:
            raise PermissionError(check.reason or "téléchargement non autorisé")
        jid = job_id(url)
        job = await self.get(jid)
        if job and job.status in ("queued", "running", "done"):
            await self.db.run(lambda: self.db.conn.execute(
                "UPDATE downloads SET accessed_at = ? WHERE id = ?", (time.time(), jid)))
            return job
        job = DownloadJob(id=jid, url=url, title=check.title, license=check.license, uploader=check.uploader)
        self.jobs[jid] = job
        await self._save(job)
        task = asyncio.create_task(self._run(job))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return job

    async def _run(self, job: DownloadJob) -> None:
        target = self.dir / job.id
        try:
            async with self.slots:
                job.status, job.progress = "running", 0.0
                await self._save(job)
                shutil.rmtree(target, ignore_errors=True)
                target.mkdir(parents=True)

                def progress(p: float) -> None:
                    job.progress = round(min(max(p, 0.0), 1.0), 3)
                await asyncio.to_thread(fetch, job.url, target, self.cache_dir, self.max_bytes, progress)
                files = sorted(p for p in target.iterdir() if p.is_file() and not p.name.endswith(".part"))
                if not files:
                    raise RuntimeError("aucun fichier obtenu (trop volumineux ?)")
                if len(files) == 1:
                    final = files[0]
                else:  # livre en chapitres : une archive, sans recompression
                    final = target / f"{_safe_name(job.title or job.id)}.zip"
                    await asyncio.to_thread(_zip, files, final)
                job.filename, job.size = final.name, final.stat().st_size
                job.status, job.progress = "done", 1.0
        except Exception as exc:
            log.warning("Téléchargement %s : %r", job.url, exc)
            shutil.rmtree(target, ignore_errors=True)
            job.status, job.error = "error", _message(exc)
        finally:
            await self._save(job)
            self.jobs.pop(job.id, None)
        if job.status == "done":
            await self.prune()

    def file(self, job: DownloadJob) -> Path | None:
        path = self.dir / job.id / (job.filename or "")
        return path if job.status == "done" and job.filename and path.is_file() else None

    async def touch(self, jid: str) -> None:
        await self.db.run(lambda: self.db.conn.execute(
            "UPDATE downloads SET accessed_at = ? WHERE id = ?", (time.time(), jid)))

    async def prune(self) -> None:
        """Supprime les fichiers trop anciens, puis les moins récemment demandés au-delà
        de la place allouée."""
        rows = await self.db.run(lambda: self.db.conn.execute(
            "SELECT id, data, accessed_at FROM downloads ORDER BY accessed_at").fetchall())
        done = [(r[0], DownloadJob.model_validate_json(r[1]), r[2]) for r in rows]
        done = [(i, j, a) for i, j, a in done if j.status == "done"]
        total = sum(j.size or 0 for _, j, _ in done)
        now = time.time()
        for jid, job, accessed in done:
            if accessed > now - self.keep and total <= self.max_total:
                continue
            shutil.rmtree(self.dir / jid, ignore_errors=True)
            total -= job.size or 0
            await self.db.run(lambda i=jid: self.db.conn.execute("DELETE FROM downloads WHERE id = ?", (i,)))


def _zip(files: list[Path], archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for f in files:
            z.write(f, f.name)
    for f in files:
        f.unlink()


def _message(exc: Exception) -> str:
    text = str(exc).removeprefix("ERROR: ").strip()
    if "File is larger than max-filesize" in text:
        return "fichier trop volumineux"
    return (text.splitlines() or ["erreur"])[0][:200]

