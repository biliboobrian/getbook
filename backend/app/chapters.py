"""Chapitres d'un livre audio en un seul fichier : ceux inscrits dans le fichier (yt-dlp y
copie les chapitres de la vidéo d'origine), sinon des repères placés sur les longs silences
(les lecteurs marquent une pause plus longue entre deux chapitres qu'entre deux phrases).

Analyse faite une fois par fichier (ffprobe / ffmpeg), le résultat est gardé en base."""
import json
import re
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

MIN_DURATION = 20 * 60  # plus court : pas de découpage par les silences
MIN_PART = 5 * 60  # durée minimale d'une partie détectée
MIN_SILENCE = 1.5  # pauses relevées par ffmpeg (secondes)
CUT_SILENCE = 2.5  # pause minimale pour couper (seuil relevé si le lecteur fait de longues pauses)
SILENCE_RE = re.compile(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)")


class Chapter(BaseModel):
    title: str
    start: float  # secondes


class Chapters(BaseModel):
    status: Literal["ready", "pending", "none"]  # none : pas de chapitres (fichier court, archive…)
    source: Literal["file", "silence"] | None = None
    chapters: list[Chapter] = []


class AudioInfo(BaseModel):
    """Format de compression d'un fichier audio (ffprobe)."""
    codec: str  # mp3, aac, opus…
    profile: str | None = None  # ex. LC, HE-AAC
    bitrate: int | None = None  # kbit/s
    sample_rate: int | None = None  # Hz
    channels: int | None = None
    duration: float | None = None  # secondes (None pour une archive de pistes)


def audio_info(path: Path) -> AudioInfo | None:
    """Codec, débit, fréquence et canaux de la 1re piste audio du fichier."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-select_streams", "a:0",
         "-show_streams", "-show_format", str(path)],
        capture_output=True, text=True, timeout=60, check=True).stdout
    data = json.loads(out)
    streams = data.get("streams") or []
    if not streams:
        return None
    stream, fmt = streams[0], data.get("format") or {}

    def number(value: object) -> float | None:
        try:
            return float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    rate = number(stream.get("bit_rate")) or number(fmt.get("bit_rate"))
    sample = number(stream.get("sample_rate"))
    profile = stream.get("profile")
    return AudioInfo(
        codec=str(stream.get("codec_name") or "inconnu"),
        profile=profile if profile and str(profile).lower() not in ("unknown", "none") else None,
        bitrate=round(rate / 1000) if rate else None,
        sample_rate=int(sample) if sample else None,
        channels=stream.get("channels") if isinstance(stream.get("channels"), int) else None,
        duration=number(fmt.get("duration")))


def file_chapters(path: Path) -> tuple[list[Chapter], float]:
    """Chapitres inscrits dans le fichier, et sa durée."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_chapters", "-show_format", str(path)],
        capture_output=True, text=True, timeout=120, check=True).stdout
    data = json.loads(out)
    duration = float(data.get("format", {}).get("duration") or 0)
    chapters = []
    for n, c in enumerate(data.get("chapters", [])):
        title = (c.get("tags") or {}).get("title", "").strip() or f"Chapitre {n + 1}"
        chapters.append(Chapter(title=title, start=round(float(c.get("start_time", 0)), 2)))
    return chapters, duration


def silences(path: Path) -> list[tuple[float, float]]:
    """Pauses du fichier : (milieu de la pause, durée)."""
    proc = subprocess.run(
        ["ffmpeg", "-nostats", "-hide_banner", "-vn", "-i", str(path),
         "-af", f"silencedetect=noise=-35dB:d={MIN_SILENCE}", "-f", "null", "-"],
        capture_output=True, text=True, timeout=3600)
    return [(float(end) - float(d) / 2, float(d)) for end, d in SILENCE_RE.findall(proc.stderr)]


def silence_cuts(pauses: list[tuple[float, float]], duration: float) -> list[float]:
    """Coupures retenues : les pauses nettement plus longues que les pauses ordinaires
    (5 % les plus longues, au moins CUT_SILENCE), des plus longues aux plus courtes, en
    gardant des parties d'au moins MIN_PART."""
    if duration < MIN_DURATION or not pauses:
        return []
    lengths = sorted(d for _, d in pauses)
    threshold = max(CUT_SILENCE, lengths[int(len(lengths) * 0.95)] if len(lengths) >= 20 else 0)
    cuts: list[float] = []
    for at, d in sorted(pauses, key=lambda p: -p[1]):
        if d < threshold:
            break
        if at < MIN_PART or duration - at < MIN_PART or any(abs(at - c) < MIN_PART for c in cuts):
            continue
        cuts.append(at)
    return sorted(cuts)


def analyse(path: Path) -> Chapters:
    chapters, duration = file_chapters(path)
    if len(chapters) >= 2:
        return Chapters(status="ready", source="file", chapters=chapters)
    if duration < MIN_DURATION:
        return Chapters(status="none")
    cuts = silence_cuts(silences(path), duration)
    if not cuts:
        return Chapters(status="none")
    starts = [0.0, *cuts]
    return Chapters(status="ready", source="silence",
                    chapters=[Chapter(title=f"Partie {n + 1}", start=round(s, 2)) for n, s in enumerate(starts)])
