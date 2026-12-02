"""File previews for the HUD's FILESYSTEM view: images, the start of text files,
and a few seconds of video.

Only files inside the allowed folders ([filesystem] allowed) are read, only on
the local HUD (token-protected, 127.0.0.1), never through the remote API.
Videos are cut to a short, small MP4 clip with ffmpeg (so any format the
browser can't play itself still previews) and cached in data/preview_cache.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path

from . import fs
from ..persona import name as _name

log = logging.getLogger(__name__)

IMAGE_NATIVE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".avif", ".ico", ".jfif"}
IMAGE_CONVERT = {".tif", ".tiff", ".heic", ".heif", ".tga", ".dds", ".psd"}     # via ffmpeg -> JPEG
VIDEO = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".wmv", ".webm", ".flv", ".mpg", ".mpeg", ".ts", ".m2ts",
         ".mts", ".3gp", ".vob", ".ogv", ".divx"}
TEXT = {".txt", ".md", ".log", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg",
        ".conf", ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".html", ".htm", ".sql", ".ps1", ".bat", ".cmd",
        ".sh", ".c", ".h", ".cpp", ".cs", ".java", ".go", ".rs", ".rb", ".php", ".srt", ".vtt", ".nfo",
        ".env.example", ".gitignore", ".rtf", ".tex", ".lua", ".r", ".swift", ".kt", ".vb", ".reg", ".properties"}
TEXT_LIMIT = 100_000          # characters shown
CLIP_SECONDS = 5
CACHE_FILES = 60              # clips/images kept in the cache

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class PreviewError(Exception):
    pass


def _check(path: str) -> str:
    p = os.path.abspath(path)
    if not fs.is_allowed(p):
        raise PermissionError(f"That file is outside the folders {_name()} may read.")
    if not os.path.isfile(p):
        raise FileNotFoundError("That file no longer exists.")
    return p


def kind_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_NATIVE:
        return "image"
    if ext in IMAGE_CONVERT:
        return "image" if FFMPEG else "none"
    if ext in VIDEO:
        return "video" if FFMPEG else "none"
    if ext in TEXT:
        return "text"
    return "sniff"                      # unknown extension: text if it looks like text


def _read_text(p: str) -> tuple[str, bool] | None:
    with open(p, "rb") as f:
        raw = f.read(TEXT_LIMIT * 2 + 1)
    if b"\x00" in raw[:8192]:
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = raw.decode("utf-16", errors="replace")
        else:
            return None                 # binary
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    truncated = len(raw) > TEXT_LIMIT * 2 or len(text) > TEXT_LIMIT
    return text[:TEXT_LIMIT].lstrip("﻿"), truncated


def describe(path: str) -> dict:
    """What the HUD should show for a file (text is included directly)."""
    p = _check(path)
    st = os.stat(p)
    out = {"path": p, "name": os.path.basename(p), "size": st.st_size, "mtime": st.st_mtime}
    k = kind_of(p)
    if k in ("text", "sniff"):
        got = _read_text(p) if st.st_size or k == "text" else ("", False)
        if got is None:
            k = "none"
        else:
            out["text"], out["truncated"] = got
            k = "text"
    out["kind"] = k
    if k == "none":
        out["reason"] = ("No preview for this type of file yet." if FFMPEG or os.path.splitext(p)[1].lower()
                         not in VIDEO | IMAGE_CONVERT else "Video/image previews need ffmpeg installed.")
    return out


# ---------------------------------------------------------------- cache
def _cache_dir() -> Path:
    from ..config import PROJECT_ROOT

    d = PROJECT_ROOT / "data" / "preview_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_path(p: str, suffix: str) -> Path:
    st = os.stat(p)
    h = hashlib.sha1(f"{os.path.normcase(p)}|{st.st_mtime}|{st.st_size}".encode()).hexdigest()[:20]
    return _cache_dir() / f"{h}{suffix}"


def _trim_cache() -> None:
    files = sorted(_cache_dir().glob("*.*"), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[CACHE_FILES:]:
        try:
            f.unlink()
        except OSError:
            pass


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _run(cmd: list[str], timeout: float) -> None:
    r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise PreviewError((r.stderr or b"").decode(errors="replace").strip()[-300:] or "ffmpeg failed")


def _duration(p: str) -> float:
    if not FFPROBE:
        return 0.0
    try:
        r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                           capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return float(r.stdout.decode().strip() or 0)
    except (ValueError, subprocess.SubprocessError, OSError):
        return 0.0


# ---------------------------------------------------------------- media
def image_file(path: str) -> Path:
    """A file the browser can show: the original, or a JPEG made by ffmpeg."""
    p = _check(path)
    if os.path.splitext(p)[1].lower() in IMAGE_NATIVE:
        return Path(p)
    if not FFMPEG:
        raise PreviewError("ffmpeg isn't installed")
    out = _cache_path(p, ".jpg")
    with _lock(str(out)):
        if not out.exists():
            tmp = out.with_suffix(".part.jpg")
            _run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", p, "-frames:v", "1",
                  "-vf", "scale='min(1920,iw)':-2", "-q:v", "3", "-y", str(tmp)], 60)
            os.replace(tmp, out)
            _trim_cache()
    return out


def video_clip(path: str) -> Path:
    """A few seconds from about 10% into the video, as a small MP4 (H.264/AAC) every browser plays."""
    p = _check(path)
    if not FFMPEG:
        raise PreviewError("ffmpeg isn't installed")
    out = _cache_path(p, ".mp4")
    with _lock(str(out)):
        if not out.exists():
            dur = _duration(p)
            start = min(dur * 0.1, max(0.0, dur - CLIP_SECONDS)) if dur > CLIP_SECONDS else 0.0
            tmp = out.with_suffix(".part.mp4")
            _run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{start:.2f}", "-i", p,
                  "-t", str(CLIP_SECONDS), "-map", "0:v:0", "-map", "0:a:0?",
                  "-vf", "scale='min(854,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                  "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-sn", "-dn",
                  "-movflags", "+faststart", "-y", str(tmp)], 120)
            os.replace(tmp, out)
            _trim_cache()
    return out
