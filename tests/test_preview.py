import subprocess

import pytest

from jarvis.web import fs, preview


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "files"
    r.mkdir()
    fs.set_allowed([str(r)])
    monkeypatch.setattr(preview, "_cache_dir", lambda: tmp_path)
    return r


def test_text_and_binary(root):
    (root / "notes.txt").write_bytes(b"hello\nworld")
    (root / "README").write_text("no extension but text", encoding="utf-8")
    (root / "blob.dat").write_bytes(b"\x00\x01\x02" * 100)
    d = preview.describe(str(root / "notes.txt"))
    assert d["kind"] == "text" and d["text"] == "hello\nworld" and not d["truncated"]
    assert preview.describe(str(root / "README"))["kind"] == "text"          # sniffed
    assert preview.describe(str(root / "blob.dat"))["kind"] == "none"


def test_long_text_is_cut(root):
    (root / "big.log").write_text("x" * (preview.TEXT_LIMIT + 500), encoding="utf-8")
    d = preview.describe(str(root / "big.log"))
    assert len(d["text"]) == preview.TEXT_LIMIT and d["truncated"]


def test_only_allowed_folders(root, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("no")
    with pytest.raises(PermissionError):
        preview.describe(str(outside))
    with pytest.raises(PermissionError):
        preview.video_clip(str(outside))


def test_image_kind(root):
    (root / "a.PNG").write_bytes(b"\x89PNG")
    assert preview.describe(str(root / "a.PNG"))["kind"] == "image"
    assert preview.image_file(str(root / "a.PNG")) == root / "a.PNG"        # served as is


@pytest.mark.skipif(not preview.FFMPEG, reason="needs ffmpeg")
def test_video_clip(root):
    src = root / "test.mkv"
    subprocess.run([preview.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=12:size=320x240:rate=15",
                    "-c:v", "libx264", "-y", str(src)], check=True)
    assert preview.describe(str(src))["kind"] == "video"
    clip = preview.video_clip(str(src))
    assert clip.suffix == ".mp4" and clip.stat().st_size > 1000
    assert preview.video_clip(str(src)) == clip                               # cached
    dur = float(subprocess.run([preview.FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(clip)], capture_output=True).stdout)
    assert 4 <= dur <= 6
