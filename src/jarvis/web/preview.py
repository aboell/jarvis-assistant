"""File previews for the HUD's FILESYSTEM view: images, the start of text files,
a few seconds of video, PDFs (the browser's own viewer), Word documents (DOCX, as
HTML) and spreadsheets (XLSX, the first rows of each sheet); and opening a file in
its usual program.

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
PDF = {".pdf"}
DOCX = {".docx", ".docm"}
SHEET = {".xlsx", ".xlsm"}
DOC_LIMIT = 50 * 1024 * 1024  # bigger documents/spreadsheets aren't converted
SHEET_ROWS, SHEET_COLS, SHEETS = 200, 40, 30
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
    if ext in PDF:
        return "pdf"
    if ext in DOCX:
        return "docx"
    if ext in SHEET:
        return "sheet"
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


# ---------------------------------------------------------------- documents
def pdf_file(path: str) -> Path:
    p = _check(path)
    if os.path.splitext(p)[1].lower() not in PDF:
        raise PreviewError("not a PDF")
    return Path(p)


def _doc_check(path: str, exts: set[str]) -> str:
    p = _check(path)
    if os.path.splitext(p)[1].lower() not in exts:
        raise PreviewError("not a supported document")
    if os.path.getsize(p) > DOC_LIMIT:
        raise PreviewError("it's over 50 MB, too big to preview. Double-click to open it")
    return p


def docx_html(path: str) -> dict:
    """A Word document as HTML (headings, lists, tables, pictures). The HUD shows it in a sandboxed frame."""
    p = _doc_check(path, DOCX)
    try:
        import mammoth
    except ImportError as e:
        raise PreviewError("DOCX previews need the mammoth package (uv sync)") from e
    try:
        with open(p, "rb") as f:
            r = mammoth.convert_to_html(f)
    except Exception as e:  # noqa: BLE001 - damaged or not really a DOCX
        raise PreviewError(f"couldn't read the document ({type(e).__name__})") from e
    return {"html": r.value}


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return f"{v:.10g}"
    if hasattr(v, "isoformat"):
        t = v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "date") else v.isoformat()
        return t[:-9] if t.endswith(" 00:00:00") else t
    return str(v)


def sheet_data(path: str) -> dict:
    """The first rows and columns of each sheet in a workbook (saved values, not formulas)."""
    p = _doc_check(path, SHEET)
    try:
        import openpyxl
    except ImportError as e:
        raise PreviewError("XLSX previews need the openpyxl package (uv sync)") from e
    try:
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - damaged, encrypted or not really an XLSX
        raise PreviewError(f"couldn't read the workbook ({type(e).__name__})") from e
    try:
        sheets = []
        for ws in wb.worksheets[:SHEETS]:
            rows, more_rows, more_cols = [], False, False
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= SHEET_ROWS:
                    more_rows = True
                    break
                vals = [_cell(v) for v in row]
                if len(vals) > SHEET_COLS:
                    more_cols, vals = True, vals[:SHEET_COLS]
                rows.append(vals)
            while rows and not any(rows[-1]):          # trailing blank rows
                rows.pop()
            width = max((max((j + 1 for j, v in enumerate(r) if v), default=0) for r in rows), default=0)
            rows = [r[:width] + [""] * (width - len(r[:width])) for r in rows]
            sheets.append({"name": ws.title, "rows": rows, "more_rows": more_rows, "more_cols": more_cols,
                           "total_rows": ws.max_row or len(rows)})
        return {"sheets": sheets, "more_sheets": len(wb.worksheets) > SHEETS}
    finally:
        wb.close()


# ---------------------------------------------------------------- open
def open_default(path: str) -> dict:
    """Open a file in the usual program for its type. Programs and scripts are never run: they're shown
    selected in the file manager instead."""
    from .. import platforms as osx
    from ..platforms.common import RUNNABLE

    p = _check(path)
    name = os.path.basename(p)
    if os.path.splitext(p)[1].lower() in RUNNABLE:
        osx.reveal(p)
        return {"ok": True, "shown": True,
                "message": f"{name} is a program or script, so it's shown in {osx.FILE_MANAGER} instead."}
    try:
        osx.open_path(p)  # a document in an allowed folder, not a program
    except (OSError, osx.Unsupported) as e:
        return {"ok": False, "message": f"Couldn't open {name}: {getattr(e, 'strerror', None) or e}"}
    return {"ok": True, "message": f"Opened {name}."}
