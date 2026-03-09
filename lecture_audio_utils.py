"""
Shared naming and date logic for lecture/series video → dated MP3 workflows.
Use a configurable --prefix (e.g. "eskatologi", "physics_101") so the same scripts
work for any series; output names are {prefix}_{day:02d}_{month:02d}_{year}.mp3
or same extension for audio-only passthrough.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

try:
    from imageio_ffmpeg import get_ffmpeg_exe
except ImportError:
    get_ffmpeg_exe = None

# Video + common audio-only extensions (for source scanning and merge)
MEDIA_EXT = {".mp4", ".mkv", ".avi", ".mov", ".m4a", ".webm", ".wmv", ".flv", ".mp3", ".wav"}

MONTH_NAMES = {
    "jan": 1, "januari": 1, "feb": 2, "februari": 2, "mar": 3, "maret": 3,
    "apr": 4, "april": 4, "mei": 5, "may": 5, "jun": 6, "juni": 6, "jul": 7, "juli": 7,
    "aug": 8, "agus": 8, "sep": 9, "sept": 9, "okt": 10, "oct": 10, "nov": 11, "des": 12, "dec": 12,
}


def default_year() -> int:
    return datetime.now().year


def get_ffmpeg() -> str:
    if get_ffmpeg_exe is not None:
        try:
            return get_ffmpeg_exe()
        except RuntimeError:
            pass
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    print("FFmpeg not found. Install: pip install imageio-ffmpeg  (or install ffmpeg on PATH)", file=sys.stderr)
    sys.exit(1)


def has_video_stream(ffmpeg_exe: str | None, path: Path) -> bool:
    """Return True if the file has at least one video stream (False for audio-only)."""
    if not ffmpeg_exe:
        return False
    ffprobe = Path(ffmpeg_exe).parent / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
    if not ffprobe.exists():
        return False
    out = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return out.returncode == 0 and out.stdout.strip() == "video"


def parse_date_from_filename(name: str, default_year_val: int | None = None) -> tuple[int, int, int] | None:
    """
    Extract (day, month, year) from filename.
    default_year_val: used when year is not in filename; if None, uses current year.
    Returns None if no date could be parsed.
    """
    year = default_year_val if default_year_val is not None else default_year()
    name_lower = name.lower()

    # YYYY-MM-DD (e.g. Zoom Meeting 2026-02-13 ...)
    m = re.search(r"20\d{2}-(\d{1,2})-(\d{1,2})", name, re.IGNORECASE)
    if m:
        year = int(m.group(0)[:4])
        month = int(m.group(1))
        day = int(m.group(2))
        return (day, month, year)

    # YYYY-MM only (e.g. Zoom Meeting 2026-02)
    m = re.search(r"(20\d{2})-(\d{1,2})(?:\s|$|[^\d])", name)
    if m:
        year = int(m.group(1))
        month = int(m.group(2))
        return (1, month, year)

    # DD-MM-YYYY or D-M-YYYY (e.g. 20-02-2026)
    m = re.search(r"(\d{1,2})-(\d{1,2})-(20\d{2})", name)
    if m:
        day = int(m.group(1))
        month = int(m.group(2))
        year = int(m.group(3))
        return (day, month, year)

    # "21 Feb" or "28 Feb" or "6 Feb"
    m = re.search(r"(\d{1,2})\s+([a-z]+)\s*$", name_lower)
    if m:
        day = int(m.group(1))
        mon_str = m.group(2).strip()
        for key, val in MONTH_NAMES.items():
            if mon_str.startswith(key) or key.startswith(mon_str):
                return (day, val, year)
        return (day, 1, year)

    # "6.2" as in Lecture 6.2 → treat as 6 Feb (day 6, month 2)
    m = re.search(r"(\d{1,2})\.(\d{1,2})\s*$", name)
    if m:
        day = int(m.group(1))
        month = int(m.group(2))
        if 1 <= month <= 12:
            return (day, month, year)
        return (day, 2, year)

    return None


def get_date_from_file_metadata(
    path: Path,
    ffmpeg_exe: str | None = None,
) -> tuple[int, int, int] | None:
    """
    Get (day, month, year) from file when filename has no date.
    Tries: (1) media creation_time via ffprobe, (2) file mtime.
    ffmpeg_exe: path to ffmpeg (ffprobe is looked up next to it). If None, only mtime is used.
    """
    # 1) Try ffprobe format tags creation_time (e.g. "2026-02-21T10:30:00.000000Z")
    if ffmpeg_exe:
        ffprobe = Path(ffmpeg_exe).parent / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
        if ffprobe.exists():
            out = subprocess.run(
                [
                    str(ffprobe),
                    "-v", "error",
                    "-show_entries", "format_tags=creation_time",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if out.returncode == 0 and out.stdout and out.stdout.strip():
                raw = out.stdout.strip()
                # Parse ISO-like: 2026-02-21 or 2026-02-21T10:30:00...
                m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
                if m:
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    if 1 <= mo <= 12 and 1 <= d <= 31:
                        return (d, mo, y)
    # 2) Fallback: file modification time
    try:
        mtime = path.stat().st_mtime
        dt = datetime.fromtimestamp(mtime)
        return (dt.day, dt.month, dt.year)
    except OSError:
        pass
    return None


def output_basename(prefix: str, day: int, month: int, year: int) -> str:
    """Output filename base (no extension): {prefix}_{day:02d}_{month:02d}_{year}."""
    return f"{prefix}_{day:02d}_{month:02d}_{year}"


def same_date_group(name: str, prefix: str) -> str | None:
    """
    Return the date key (DD_MM_YYYY) if the file matches {prefix}_DD_MM_YYYY.<ext> or
    {prefix}_DD_MM_YYYY_2.<ext>; otherwise None. Used for duplicate grouping in
    postprocess and merge scripts. Supports .mp3, .m4a, and other MEDIA_EXT.
    """
    safe = re.escape(prefix)
    # Match any known media extension (e.g. .mp3, .m4a)
    ext_group = "|".join(re.escape(e.lstrip(".")) for e in MEDIA_EXT)
    m = re.match(rf"^{safe}_(\d{{2}}_\d{{2}}_\d{{4}})(?:_\d+)?\.(?:{ext_group})$", name, re.IGNORECASE)
    return m.group(1) if m else None


def event_speaker_group_key(name: str) -> str:
    """
    Derive a stable key from event/speaker-style filenames (no dates).
    Removes part/episode suffixes and normalizes for grouping.
    Use when recordings are named by event and speaker, not by date.
    """
    stem = Path(name).stem
    # Remove common part patterns (Part 1, Ep 2, (1), - 1) from the end
    base = re.sub(r"\s*part\s*\d+\s*$", "", stem, flags=re.IGNORECASE)
    base = re.sub(r"\s*ep(?:isode)?\.?\s*\d+\s*$", "", base, flags=re.IGNORECASE)
    base = re.sub(r"\s*\(\d+\)\s*$", "", base)
    base = re.sub(r"\s*-\s*\d+\s*$", "", base)
    base = base.strip()
    key = base.lower().replace(" ", "_")
    key = re.sub(r"[^\w\-.]", "", key).strip("_")
    return key or stem
