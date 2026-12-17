"""Téléchargement (yt-dlp) des liens web des sites pris en charge (YouTube, Dailymotion,
Vimeo, SoundCloud, archive.org / LibriVox). Le fichier est préparé sur le serveur à partir
de la meilleure piste audio disponible, converti en Opus (.opus, 64 kbit/s) avec ffmpeg, puis
proposé au téléchargement dans l'app.

La licence déclarée par la source n'est pas une condition : elle est affichée à côté du
bouton (voir licenses.py). Seuls ces sites sont acceptés (pas d'URL arbitraire)."""
import asyncio
import hashlib
import logging
import os
import shutil
import signal
import struct
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from . import chapters as chapters_mod
from .chapters import Chapters
from .db import Database
from .licenses import DEFAULT_POLICY, LicensePolicy, SeenLicense

log = logging.getLogger("getbook.downloads")

MEDIA_HOSTS = ("youtube.com", "youtu.be", "dailymotion.com", "dai.ly", "vimeo.com",
               "soundcloud.com", "archive.org")
POLICY_KEY = "licenses"  # réglage de l'administration (app_settings)
CHECK_TTL = 7 * 24 * 3600
CHECK_ERROR_TTL = 15 * 60
MAX_ENTRIES = 300  # chapitres d'un livre audio (archive.org)
# Opus (.opus) : à débit égal, le meilleur codec avec perte (devant AAC, loin devant le MP3) ;
# lu par Chrome, Firefox, Edge (Android, ordinateurs) et les Safari récents
AUDIO_FORMAT = "opus"  # format livré ; un fichier préparé dans un autre format est refait
AUDIO_KBPS = 64  # largement suffisant pour la voix (livres audio)
AUDIO_BYTES_PER_SEC = AUDIO_KBPS * 1000 / 8  # sert à estimer l'avancement de la conversion

SCHEMA = """
DROP TABLE IF EXISTS media_checks;     -- remplacée par media_probes (verdict recalculé)
CREATE TABLE IF NOT EXISTS media_probes (
    url        TEXT PRIMARY KEY,
    data       TEXT NOT NULL,          -- Probe (JSON) : licence brute déclarée par la source
    expires_at REAL NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS downloads (
    id          TEXT PRIMARY KEY,      -- empreinte de l'URL
    data        TEXT NOT NULL,         -- DownloadJob (JSON)
    accessed_at REAL NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS download_chapters (
    id          TEXT PRIMARY KEY,      -- téléchargement
    data        TEXT NOT NULL          -- Chapters (JSON) : chapitres du fichier ou silences
) WITHOUT ROWID;
"""


class MediaCheck(BaseModel):
    url: str
    allowed: bool
    license: str | None = None
    license_key: str | None = None  # licence libre reconnue (clé de licenses.py), pour l'affichage
    title: str | None = None
    uploader: str | None = None
    reason: str | None = None  # pourquoi le téléchargement n'est pas proposé


class Probe(BaseModel):
    """Ce que yt-dlp a trouvé sur le lien ; le verdict en est déduit selon les licences acceptées."""
    error: bool = False
    license: str | None = None
    title: str | None = None
    uploader: str | None = None
    playlist: bool = False
    extractor: str | None = None


class BookRef(BaseModel):
    """Livre de la page où le lien a été trouvé (jaquette et titre dans la bibliothèque)."""
    key: str = Field(max_length=200)
    title: str = Field(max_length=500)
    authors: list[str] = Field(default_factory=list, max_length=20)
    cover: str | None = Field(default=None, max_length=500)


class Requester(BaseModel):
    """Compte qui a demandé la préparation d'un livre audio."""
    id: int
    login: str


class DownloadJob(BaseModel):
    id: str
    url: str
    status: Literal["queued", "running", "done", "error"] = "queued"
    title: str | None = None
    license: str | None = None
    uploader: str | None = None
    progress: float | None = None  # 0..1, de l'étape en cours
    phase: Literal["download", "convert"] | None = None  # étape en cours (status running)
    filename: str | None = None
    size: int | None = None
    format: str | None = None  # format audio livré (AUDIO_FORMAT au moment de la préparation)
    book: BookRef | None = None
    audio: chapters_mod.AudioInfo | None = None  # format de compression (codec, débit…)
    error: str | None = None
    requesters: list[Requester] = Field(default_factory=list)  # comptes qui attendent ce fichier
    # calculés pour le compte qui consulte (API), jamais enregistrés
    mine: bool = False  # demandé par ce compte
    can_cancel: bool = False  # ce compte peut l'interrompre (le sien, ou administrateur)


class Track(BaseModel):
    """Piste écoutable dans l'app : le fichier lui-même, ou un chapitre de l'archive."""
    index: int
    name: str
    size: int


def _audio_info(path: Path) -> "chapters_mod.AudioInfo | None":
    try:
        return chapters_mod.audio_info(path)
    except Exception as exc:  # ffprobe absent, fichier illisible : format inconnu
        log.warning("Format de %s : %r", path.name, exc)
        return None


def zip_tracks(archive: Path) -> list[tuple[str, int, int]]:
    """Chapitres audio d'une archive non compressée : (nom, position des octets, taille).
    Chaque chapitre est lisible directement dans l'archive, sans l'extraire."""
    out = []
    with zipfile.ZipFile(archive) as z, archive.open("rb") as f:
        for info in z.infolist():
            if info.compress_type != zipfile.ZIP_STORED or Path(info.filename).suffix.lower() not in AUDIO_TYPES:
                continue
            f.seek(info.header_offset)
            header = f.read(30)
            name_len, extra_len = struct.unpack("<HH", header[26:30])
            out.append((info.filename, info.header_offset + 30 + name_len + extra_len, info.file_size))
    return out


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")


def is_media_url(url: str) -> bool:
    parts = urlsplit(url)
    h = host(url)
    return parts.scheme in ("http", "https") and any(h == d or h.endswith("." + d) for d in MEDIA_HOSTS)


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


def _kill_children(marker: str) -> None:
    """Arrête les processus fils (ffmpeg lancé par yt-dlp) qui travaillent dans le dossier
    marker (Linux : /proc ; ailleurs, la conversion en cours va à son terme)."""
    me = os.getpid()
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1]) != me:
                continue
            if marker.encode() in (proc / "cmdline").read_bytes():
                os.kill(int(proc.name), signal.SIGTERM)
        except (OSError, ValueError, IndexError):
            continue


def fetch(url: str, target: Path, cache_dir: Path, max_bytes: int, on_progress,
          cancel: threading.Event | None = None) -> None:
    """Télécharge la meilleure piste audio (ou le fichier de chaque chapitre) dans target,
    puis la convertit en Opus (.opus). cancel : interrompt le téléchargement (au prochain
    bloc reçu) ou la conversion (ffmpeg arrêté) ; yt-dlp lève alors une exception."""
    import yt_dlp

    cancel = cancel or threading.Event()

    def check_cancel() -> None:
        if cancel.is_set():
            raise yt_dlp.utils.DownloadCancelled("préparation interrompue")

    def report(info: dict, part: float, phase: str) -> None:
        n, count = info.get("playlist_index"), info.get("n_entries")
        on_progress(((n - 1) + part) / count if n and count else part, phase)

    def hook(d: dict) -> None:
        check_cancel()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                report(d.get("info_dict") or {}, d["downloaded_bytes"] / total, "download")

    # conversion : ffmpeg ne donne pas d'avancement à yt-dlp ; il est estimé d'après la
    # taille du fichier en cours d'écriture et la durée du contenu
    # yt-dlp peut signaler deux fois le début d'une même conversion : un seul suivi par fichier,
    # et tous arrêtés à la fin de la conversion (elles se font l'une après l'autre)
    watchers: dict[str, tuple[threading.Event, threading.Thread]] = {}

    def watch(info: dict, out: Path, expected: float, stop: threading.Event) -> None:
        while not stop.wait(1.0):
            try:
                size = out.stat().st_size
            except OSError:
                continue
            report(info, min(size / expected, 0.99), "convert")

    def stop_watchers() -> None:
        for stop, thread in watchers.values():
            stop.set()
            if thread is not threading.current_thread():
                thread.join()
        watchers.clear()

    def pp_hook(d: dict) -> None:
        if d.get("postprocessor") != "ExtractAudio":
            return
        check_cancel()
        info = d.get("info_dict") or {}
        if d.get("status") == "started":
            source, duration = info.get("filepath"), info.get("duration")
            key = str(Path(source).with_suffix("")) if source else ""
            if key in watchers:
                return
            report(info, 0.0, "convert")
            if source and duration:
                stop = threading.Event()
                out = Path(source).with_suffix("." + AUDIO_FORMAT)
                t = threading.Thread(target=watch, args=(info, out, duration * AUDIO_BYTES_PER_SEC, stop), daemon=True)
                watchers[key] = (stop, t)
                t.start()
        elif d.get("status") == "finished":
            stop_watchers()
            report(info, 1.0, "convert")

    opts = _base_options(cache_dir) | {
        # meilleure piste audio ; Opus (YouTube) de préférence à une piste AAC déjà compressée
        # qu'ffmpeg recopierait sans la réduire
        "format": "bestaudio[acodec^=opus]/bestaudio/best",
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": AUDIO_FORMAT, "preferredquality": str(AUDIO_KBPS)},
            {"key": "FFmpegMetadata"},  # titre, auteur… lisibles par les lecteurs audio
        ],
        # piste déjà en Opus (YouTube, ~130 kbit/s) : yt-dlp la recopierait telle quelle ; ces
        # options, placées après les siennes, imposent le réencodage au débit voulu
        "postprocessor_args": {"extractaudio": ["-c:a", "libopus", "-b:a", f"{AUDIO_KBPS}k"]},
        "outtmpl": str(target / "%(playlist_index&{:03d} - |)s%(title).120B.%(ext)s"),
        "windowsfilenames": False,
        "max_filesize": max_bytes,
        "playlistend": MAX_ENTRIES,
        "progress_hooks": [hook],
        "postprocessor_hooks": [pp_hook],
        "retries": 5, "fragment_retries": 5,
    }
    # interruption pendant une conversion : ffmpeg ne repasse pas par les hooks, il est arrêté
    finished = threading.Event()

    def guard() -> None:
        while not finished.wait(0.5):
            if cancel.is_set():
                _kill_children(str(target))

    threading.Thread(target=guard, daemon=True).start()
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        check_cancel()
    finally:
        finished.set()
        stop_watchers()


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
        self.running: dict[str, asyncio.Task] = {}  # préparation de chaque téléchargement en cours
        self.cancels: dict[str, threading.Event] = {}  # demandes d'interruption
        self.previous: dict[str, DownloadJob] = {}  # fichier d'un ancien format, gardé tant que
        # sa nouvelle préparation attend son tour (rendu si elle est annulée)
        self.slots = asyncio.Semaphore(concurrent)
        self.check_locks: dict[str, asyncio.Lock] = {}
        self.analyses: dict[str, asyncio.Task] = {}  # chapitres en cours de recherche
        self.analysis_slot = asyncio.Semaphore(1)  # une analyse à la fois (calcul)
        db.conn.executescript(SCHEMA)
        saved = db.get_setting(POLICY_KEY)
        self.policy = LicensePolicy.model_validate_json(saved) if saved else DEFAULT_POLICY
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
    async def set_policy(self, policy: LicensePolicy) -> None:
        await self.db.run(self.db.save_setting, POLICY_KEY, policy.model_dump_json())
        self.policy = policy

    def verdict(self, url: str, probe_: Probe) -> MediaCheck:
        if probe_.error:
            return MediaCheck(url=url, allowed=False, reason="contenu inaccessible")
        if probe_.playlist and probe_.extractor != "ArchiveOrg":
            allowed, reason = False, "liste de lecture non prise en charge"
        else:
            allowed, reason = self.policy.verdict(probe_.license)
        return MediaCheck(url=url, allowed=allowed, license=probe_.license,
                          license_key=self.policy.classify(probe_.license),
                          title=probe_.title, uploader=probe_.uploader, reason=reason)

    async def check(self, url: str) -> MediaCheck:
        if not is_media_url(url):
            return MediaCheck(url=url, allowed=False, reason="site non pris en charge")
        lock = self.check_locks.setdefault(url, asyncio.Lock())
        async with lock:
            row = await self.db.run(lambda: self.db.conn.execute(
                "SELECT data, expires_at FROM media_probes WHERE url = ?", (url,)).fetchone())
            if row and row[1] > time.time():
                return self.verdict(url, Probe.model_validate_json(row[0]))
            ttl = CHECK_TTL
            try:
                found = Probe(**await asyncio.to_thread(probe, url, self.cache_dir))
            except Exception as exc:  # vidéo supprimée, site en panne…
                log.info("Contrôle %s : %r", url, exc)
                found, ttl = Probe(error=True), CHECK_ERROR_TTL
            await self.db.run(lambda: self.db.conn.execute(
                "INSERT OR REPLACE INTO media_probes (url, data, expires_at) VALUES (?, ?, ?)",
                (url, found.model_dump_json(), time.time() + ttl)))
            return self.verdict(url, found)

    async def seen_licenses(self) -> list[SeenLicense]:
        """Licences déclarées par les liens contrôlés, avec le verdict actuel."""
        rows = await self.db.run(lambda: self.db.conn.execute("SELECT url, data FROM media_probes").fetchall())
        groups: dict[str | None, SeenLicense] = {}
        for url, data in rows:
            found = Probe.model_validate_json(data)
            if found.error:
                continue
            name = (found.license or "").strip() or None
            if name not in groups:
                allowed, reason = self.policy.verdict(name)
                groups[name] = SeenLicense(license=name, count=0, key=self.policy.classify(name),
                                           allowed=allowed, reason=reason, example=url)
            groups[name].count += 1
        order = [r.key for r in self.policy.rules]
        return sorted(groups.values(), key=lambda g: (g.key is None, order.index(g.key) if g.key else 0, -g.count))

    # --- téléchargement ---
    async def start(self, url: str, book: BookRef | None = None, by: Requester | None = None) -> DownloadJob:
        check = await self.check(url)
        if not check.allowed:
            raise PermissionError(check.reason or "téléchargement non autorisé")
        jid = job_id(url)
        job = await self.get(jid)
        if job and (job.status in ("queued", "running") or (job.status == "done" and job.format == AUDIO_FORMAT)):
            changed = False
            if book and not job.book:
                job.book, changed = book, True
            if by and job.status in ("queued", "running") and all(r.id != by.id for r in job.requesters):
                job.requesters.append(by)  # attendu aussi par ce compte
                changed = True
            if changed:
                await self._save(job)
            await self.db.run(lambda: self.db.conn.execute(
                "UPDATE downloads SET accessed_at = ? WHERE id = ?", (time.time(), jid)))
            return job
        if job and job.status == "done" and self.file(job):
            self.previous[jid] = job  # ancien format : gardé jusqu'au début de la préparation
        job = DownloadJob(id=jid, url=url, title=check.title, license=check.license, uploader=check.uploader,
                          book=book or (job.book if job else None), requesters=[by] if by else [])
        self.jobs[jid] = job
        self.cancels[jid] = threading.Event()
        await self._save(job)
        task = asyncio.create_task(self._run(job))
        self.tasks.add(task)
        self.running[jid] = task
        task.add_done_callback(self.tasks.discard)
        return job

    async def cancel(self, jid: str, by: Requester, admin: bool = False) -> bool:
        """Interrompt une préparation (en attente, téléchargement ou conversion). Un compte ne
        retire que sa propre demande : la préparation continue si d'autres comptes l'attendent
        (False). Un administrateur l'arrête quoi qu'il en soit. True : préparation arrêtée.
        LookupError : rien en cours ; PermissionError : demandée par d'autres comptes."""
        job = self.jobs.get(jid)
        if job is None or job.status not in ("queued", "running"):
            raise LookupError(jid)
        mine = any(r.id == by.id for r in job.requesters)
        if not admin and not mine:
            raise PermissionError("Préparation demandée par un autre compte")
        others = [r for r in job.requesters if r.id != by.id]
        if not admin and others:
            job.requesters = others
            await self._save(job)
            return False
        self.cancels[jid].set()
        task = self.running.get(jid)
        # en attente d'une place : la tâche s'arrête tout de suite (rien n'a été touché) ;
        # en cours : le téléchargement ou ffmpeg s'arrête dans la seconde
        if job.status == "queued" and task:
            task.cancel()
        if task:
            await asyncio.wait({task}, timeout=30)
        return True

    async def _run(self, job: DownloadJob) -> None:
        target = self.dir / job.id
        cancel = self.cancels.setdefault(job.id, threading.Event())
        started = False
        try:
            async with self.slots:
                if cancel.is_set():
                    raise asyncio.CancelledError
                job.status, job.progress, job.phase = "running", 0.0, "download"
                started = True
                self.previous.pop(job.id, None)  # l'ancien fichier est remplacé
                await self._save(job)
                shutil.rmtree(target, ignore_errors=True)
                target.mkdir(parents=True)
                await self._forget_chapters(job.id)

                def progress(p: float, phase: str = "download") -> None:
                    job.phase = phase
                    job.progress = round(min(max(p, 0.0), 1.0), 3)
                await asyncio.to_thread(fetch, job.url, target, self.cache_dir, self.max_bytes, progress, cancel)
                if cancel.is_set():
                    raise asyncio.CancelledError
                files = sorted(p for p in target.iterdir() if p.is_file() and not p.name.endswith(".part"))
                if not files:
                    raise RuntimeError("aucun fichier obtenu (trop volumineux ?)")
                job.audio = await asyncio.to_thread(_audio_info, files[0])
                if len(files) == 1:
                    final = files[0]
                else:  # livre en chapitres : une archive, sans recompression
                    if job.audio:
                        job.audio.duration = None  # celle d'une seule piste
                    final = target / f"{_safe_name(job.title or job.id)}.zip"
                    await asyncio.to_thread(_zip, files, final)
                job.filename, job.size, job.format = final.name, final.stat().st_size, AUDIO_FORMAT
                job.status, job.progress, job.phase = "done", 1.0, None
        except (Exception, asyncio.CancelledError) as exc:
            if not cancel.is_set():
                if isinstance(exc, asyncio.CancelledError):
                    raise  # arrêt du serveur
                log.warning("Téléchargement %s : %r", job.url, exc)
                shutil.rmtree(target, ignore_errors=True)
                job.status, job.error = "error", _message(exc)
            else:
                await self._cancelled(job, started)
                return
        finally:
            self.running.pop(job.id, None)
            self.cancels.pop(job.id, None)
            if not cancel.is_set():
                await self._save(job)
                self.jobs.pop(job.id, None)
        if job.status == "done":
            await self.prune()
            self._analyse_soon(job.id)

    async def _cancelled(self, job: DownloadJob, started: bool) -> None:
        """Préparation interrompue : rien n'en reste (ou l'ancien fichier, s'il n'a pas été touché)."""
        log.info("Préparation interrompue : %s", job.url)
        self.jobs.pop(job.id, None)
        previous = self.previous.pop(job.id, None)
        if previous and not started:
            await self._save(previous)
            return
        await asyncio.to_thread(shutil.rmtree, self.dir / job.id, True)
        await self.db.run(lambda: self.db.conn.execute("DELETE FROM downloads WHERE id = ?", (job.id,)))
        await self._forget_chapters(job.id)

    async def attach_book(self, jid: str, book: BookRef) -> DownloadJob | None:
        """Associe le livre d'origine à un fichier préparé avant qu'il ne soit connu
        (le premier livre trouvé est gardé)."""
        job = await self.get(jid)
        if job is None:
            return None
        if job.book is None:
            job.book = book
            await self.db.run(lambda: self.db.conn.execute(
                "UPDATE downloads SET data = ? WHERE id = ?", (job.model_dump_json(), jid)))
        return job

    async def all(self) -> list[DownloadJob]:
        """Téléchargements prêts ou en préparation, du plus récemment demandé au plus ancien
        (bibliothèque commune à tous les appareils)."""
        rows = await self.db.run(lambda: self.db.conn.execute(
            "SELECT id, data FROM downloads ORDER BY accessed_at DESC").fetchall())
        out = []
        for jid, data in rows:
            job = self.jobs.get(jid) or DownloadJob.model_validate_json(data)
            if job.status in ("queued", "running") or self.file(job):
                out.append(job)
        return out

    def file(self, job: DownloadJob) -> Path | None:
        path = self.dir / job.id / (job.filename or "")
        return path if job.status == "done" and job.filename and path.is_file() else None

    def tracks(self, path: Path) -> list[tuple[str, int, int]]:
        """Pistes du fichier préparé : lui-même, ou les chapitres de l'archive."""
        if path.suffix.lower() == ".zip":
            return zip_tracks(path)
        return [(path.name, 0, path.stat().st_size)]

    async def touch(self, jid: str) -> None:
        await self.db.run(lambda: self.db.conn.execute(
            "UPDATE downloads SET accessed_at = ? WHERE id = ?", (time.time(), jid)))

    # --- chapitres ---
    async def _forget_chapters(self, jid: str) -> None:
        await self.db.run(lambda: self.db.conn.execute("DELETE FROM download_chapters WHERE id = ?", (jid,)))

    def _analyse_soon(self, jid: str) -> None:
        if jid in self.analyses:
            return
        task = asyncio.create_task(self._analyse(jid))
        self.analyses[jid] = task
        task.add_done_callback(lambda _t: self.analyses.pop(jid, None))

    async def _analyse(self, jid: str) -> None:
        async with self.analysis_slot:
            job = await self.get(jid)
            path = self.file(job) if job else None
            if path is None:
                return
            try:
                found = await asyncio.to_thread(chapters_mod.analyse, path)
            except Exception as exc:  # ffmpeg absent, fichier illisible… : pas de chapitres
                log.warning("Chapitres de %s : %r", path.name, exc)
                found = Chapters(status="none")
            if self.file(job) is not None:  # pas supprimé pendant l'analyse
                await self.db.run(lambda: self.db.conn.execute(
                    "INSERT OR REPLACE INTO download_chapters (id, data) VALUES (?, ?)", (jid, found.model_dump_json())))

    async def probe_missing(self) -> None:
        """Format de compression des livres audio préparés avant qu'il ne soit relevé."""
        async def run() -> None:
            for job in await self.all():
                path = self.file(job) if job.status == "done" and job.audio is None else None
                if path is None or path.suffix.lower() == ".zip":
                    continue
                info = await asyncio.to_thread(_audio_info, path)
                if info and self.file(job) is not None:
                    job.audio = info
                    await self._save(job)
        task = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def analyse_missing(self) -> None:
        """Recherche, une à une, les chapitres des livres déjà présents qui n'en ont pas encore."""
        def missing() -> list[str]:
            return [r[0] for r in self.db.conn.execute(
                "SELECT d.id FROM downloads d LEFT JOIN download_chapters c ON c.id = d.id WHERE c.id IS NULL")]
        for jid in await self.db.run(missing):
            job = await self.get(jid)
            path = self.file(job) if job else None
            if path is not None and path.suffix.lower() != ".zip":
                self._analyse_soon(jid)

    async def chapters(self, jid: str) -> Chapters | None:
        """Chapitres d'un livre en un seul fichier ; recherchés à la première demande
        (« pending » en attendant). None : livre inconnu ou fichier absent."""
        job = await self.get(jid)
        path = self.file(job) if job else None
        if path is None:
            return None
        if path.suffix.lower() == ".zip":  # déjà découpé en pistes
            return Chapters(status="none")
        row = await self.db.run(lambda: self.db.conn.execute(
            "SELECT data FROM download_chapters WHERE id = ?", (jid,)).fetchone())
        if row:
            return Chapters.model_validate_json(row[0])
        self._analyse_soon(jid)
        return Chapters(status="pending")

    async def delete(self, jid: str) -> bool:
        """Supprime un livre audio (fichiers et entrée) ; refusé pendant sa préparation."""
        job = self.jobs.get(jid)
        if job and job.status in ("queued", "running"):
            raise RuntimeError("Préparation en cours : attendez qu'elle se termine")
        found = await self.db.run(lambda: self.db.conn.execute(
            "DELETE FROM downloads WHERE id = ?", (jid,)).rowcount > 0)
        await self._forget_chapters(jid)
        target = self.dir / jid
        found = found or target.is_dir()
        await asyncio.to_thread(shutil.rmtree, target, True)
        self.jobs.pop(jid, None)
        return found

    def disk_usage(self) -> dict[str, int]:
        """Place occupée sur le disque par chaque livre audio (fichiers partiels compris)."""
        usage: dict[str, int] = {}
        for d in self.dir.iterdir():
            if d.is_dir() and not d.name.startswith("."):
                usage[d.name] = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        return usage

    async def stored(self) -> list[tuple[DownloadJob, float, int]]:
        """Tous les livres audio connus, avec dernière demande et place sur le disque."""
        rows = await self.db.run(lambda: self.db.conn.execute(
            "SELECT data, accessed_at FROM downloads ORDER BY accessed_at DESC").fetchall())
        usage = await asyncio.to_thread(self.disk_usage)
        out = []
        for data, accessed in rows:
            job = DownloadJob.model_validate_json(data)
            job = self.jobs.get(job.id, job)
            size = usage.pop(job.id, 0)
            if job.status == "done" and not size:
                job.status, job.error = "error", "fichier absent du disque"
            out.append((job, accessed, size))
        return out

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
            await self._forget_chapters(jid)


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

