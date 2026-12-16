"""PDF / DOCX / XLSX previews in FILESYSTEM, and opening a file in its usual program."""

import datetime
import zipfile

import pytest

from jarvis import platforms
from jarvis.web import fs, preview

DOCX_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Quarterly plan</w:t></w:r></w:p>
<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Bold &lt;script&gt;alert(1)&lt;/script&gt;</w:t></w:r></w:p>
</w:body></w:document>"""
CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "files"
    r.mkdir()
    fs.set_allowed([str(r)])
    return r


def make_docx(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("word/document.xml", DOCX_XML)


def test_kinds(root):
    for name, kind in (("a.pdf", "pdf"), ("b.DOCX", "docx"), ("c.xlsx", "sheet")):
        (root / name).write_bytes(b"x")
        assert preview.describe(str(root / name))["kind"] == kind


def test_pdf_served_as_is(root, tmp_path):
    (root / "r.pdf").write_bytes(b"%PDF-1.4")
    assert preview.pdf_file(str(root / "r.pdf")) == root / "r.pdf"
    (root / "r.txt").write_text("no")
    with pytest.raises(preview.PreviewError):
        preview.pdf_file(str(root / "r.txt"))
    (tmp_path / "out.pdf").write_bytes(b"%PDF")
    with pytest.raises(PermissionError):
        preview.pdf_file(str(tmp_path / "out.pdf"))


def test_docx_to_html(root):
    pytest.importorskip("mammoth")
    make_docx(root / "plan.docx")
    html = preview.docx_html(str(root / "plan.docx"))["html"]
    assert "<h1>Quarterly plan</h1>" in html and "<strong>" in html
    assert "<script>" not in html and "&lt;script&gt;" in html          # the document's text stays text


def test_damaged_docx(root):
    pytest.importorskip("mammoth")
    (root / "bad.docx").write_bytes(b"not a zip")
    with pytest.raises(preview.PreviewError):
        preview.docx_html(str(root / "bad.docx"))


def test_sheet_rows(root, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    monkeypatch.setattr(preview, "SHEET_ROWS", 5)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws.append(["Item", "Cost", "Due", "Paid"])
    ws.append(["Roof", 1250.5, datetime.date(2026, 3, 1), True])
    for i in range(10):
        ws.append([f"row {i}", i])
    wb.create_sheet("Empty")
    wb.save(root / "budget.xlsx")
    d = preview.sheet_data(str(root / "budget.xlsx"))
    budget, empty = d["sheets"]
    assert budget["name"] == "Budget" and budget["more_rows"] and len(budget["rows"]) == 5
    assert budget["rows"][1] == ["Roof", "1250.5", "2026-03-01", "TRUE"]
    assert budget["rows"][2] == ["row 0", "0", "", ""]                      # padded to the sheet's width
    assert budget["total_rows"] == 12
    assert empty["rows"] == [] and not d["more_sheets"]


def test_too_big_isnt_converted(root, monkeypatch):
    monkeypatch.setattr(preview, "DOC_LIMIT", 10)
    (root / "big.xlsx").write_bytes(b"x" * 20)
    with pytest.raises(preview.PreviewError, match="too big"):
        preview.sheet_data(str(root / "big.xlsx"))


def test_open_default(root, tmp_path, monkeypatch):
    opened, shown = [], []
    monkeypatch.setattr(platforms, "open_path", lambda p: opened.append(p))
    monkeypatch.setattr(platforms, "reveal", lambda p: shown.append(p))
    (root / "report.pdf").write_bytes(b"%PDF")
    (root / "setup.exe").write_bytes(b"MZ")
    assert preview.open_default(str(root / "report.pdf"))["ok"] and opened == [str(root / "report.pdf")]
    r = preview.open_default(str(root / "setup.exe"))                         # programs are never run
    assert r["shown"] and len(opened) == 1 and shown == [str(root / "setup.exe")]
    (tmp_path / "x.pdf").write_bytes(b"%PDF")
    with pytest.raises(PermissionError):
        preview.open_default(str(tmp_path / "x.pdf"))
    assert len(opened) == 1
