"""Step 5: upload size, type, signature and DOCX archive validation."""
import asyncio
import io
import zipfile

import pytest
from fastapi import HTTPException

import app.services.file_validation as fv
from app.core.limits import BodySizeLimitMiddleware

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
EML = b"From: a@example.test\r\nTo: b@example.test\r\nSubject: Work order 12\r\n\r\nBody text\r\n"


def _docx(extra=None, include_required=True, compress_payload=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_required:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("word/document.xml", "<w:document/>")
        if compress_payload is not None:
            zf.writestr("word/media/blob.bin", compress_payload)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def _status(data, name):
    with pytest.raises(HTTPException) as e:
        fv.validate_file(data, name)
    return e.value.status_code


# ── Accepted ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("data,name,ctype", [
    (PDF, "a.pdf", "application/pdf"),
    (PNG, "a.png", "image/png"),
    (JPG, "a.JPG", "image/jpeg"),
    (b"plain notes\nline 2\n", "a.txt", "text/plain; charset=utf-8"),
    ("ശരി, മലയാളം വാചകം".encode(), "ml.txt", "text/plain; charset=utf-8"),
    (b"asset,status\nPUMP-1,open\n", "maximo.csv", "text/csv; charset=utf-8"),
    (EML, "mail.eml", "message/rfc822"),
])
def test_valid_files_pass(data, name, ctype):
    assert fv.validate_file(data, name).content_type == ctype


def test_valid_docx_passes():
    assert fv.validate_file(_docx(), "report.docx").extension == ".docx"


# ── Rejected: type / signature ────────────────────────────────────────────────
@pytest.mark.parametrize("data,name", [
    (b"<html><script>alert(1)</script></html>", "evil.pdf"),   # spoofed extension
    (PDF, "a.png"),
    (b"MZ\x90\x00 windows exe", "a.jpg"),
    (b"\x00\x01\x02binary", "a.txt"),
    (PDF, "a.txt"),                                            # binary masquerading as text
    (b"just some text, no headers", "a.eml"),
    (PDF, "a.docx"),                                           # not a zip
    (_docx(include_required=False, extra={"xl/workbook.xml": "x"}), "renamed.docx"),
])
def test_signature_mismatch_is_415(data, name):
    assert _status(data, name) == 415


@pytest.mark.parametrize("name", ["a.exe", "a.html", "a.js", "noext", "a.svg", "a.pdf.exe"])
def test_disallowed_extension_is_415(name):
    assert _status(PDF, name) == 415


@pytest.mark.parametrize("name", ["legacy.doc", "sheet.xlsx", "old.xls"])
def test_known_unsupported_formats_get_clear_415(name):
    with pytest.raises(HTTPException) as e:
        fv.validate_file(PDF, name)
    assert e.value.status_code == 415 and "not supported yet" in e.value.detail


def test_empty_file_is_400():
    assert _status(b"", "a.pdf") == 400


def test_oversize_is_413(monkeypatch):
    monkeypatch.setattr(fv, "MAX_UPLOAD_BYTES", 100)
    assert _status(PDF + b"x" * 200, "a.pdf") == 413


# ── Rejected: DOCX archive safety ─────────────────────────────────────────────
def test_docx_zip_bomb_ratio_rejected():
    bomb = _docx(compress_payload=b"\x00" * (4 * 1024 * 1024))  # ~4 MB of zeros -> tiny
    assert _status(bomb, "bomb.docx") == 415


def test_docx_total_uncompressed_limit(monkeypatch):
    monkeypatch.setattr(fv, "DOCX_MAX_UNCOMPRESSED_BYTES", 1000)
    assert _status(_docx(extra={"word/big.xml": "a" * 5000}), "big.docx") == 415


def test_docx_too_many_entries(monkeypatch):
    monkeypatch.setattr(fv, "DOCX_MAX_ENTRIES", 5)
    many = _docx(extra={f"word/p{i}.xml": "x" for i in range(10)})
    assert _status(many, "many.docx") == 415


@pytest.mark.parametrize("bad", ["../../etc/passwd", "/abs/path.xml", "word/../../x.xml"])
def test_docx_path_traversal_names_rejected(bad):
    assert _status(_docx(extra={bad: "x"}), "trav.docx") == 415


def test_docx_encrypted_entry_rejected():
    data = bytearray(_docx())
    # Set the "encrypted" general-purpose flag bit on every local + central header.
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):
        start = 0
        off = 6 if sig == b"PK\x03\x04" else 8
        while (i := data.find(sig, start)) != -1:
            data[i + off] |= 0x01
            start = i + 4
    assert _status(bytes(data), "enc.docx") == 415


# ── Streaming read cap ────────────────────────────────────────────────────────
class _FakeUpload:
    def __init__(self, data, chunk=10):
        self.data, self.pos, self.chunk = data, 0, chunk
        self.reads = 0

    async def read(self, n=-1):
        self.reads += 1
        piece = self.data[self.pos:self.pos + self.chunk]
        self.pos += len(piece)
        return piece


def test_read_upload_limited_stops_early():
    up = _FakeUpload(b"x" * 1000, chunk=10)
    with pytest.raises(HTTPException) as e:
        asyncio.run(fv.read_upload_limited(up, limit=50))
    assert e.value.status_code == 413
    assert up.pos <= 60  # stopped right after crossing the limit, did not read all 1000


# ── Body-size middleware (also covers chunked bodies with no Content-Length) ──
def _run_middleware(max_bytes, headers, chunks):
    called = {"app": False}
    sent = []

    async def inner_app(scope, receive, send):
        called["app"] = True
        while True:
            msg = await receive()
            if not msg.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    msgs = [{"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
            for i, c in enumerate(chunks)]

    async def receive():
        return msgs.pop(0)

    async def send(m):
        sent.append(m)

    mw = BodySizeLimitMiddleware(inner_app, max_bytes=max_bytes)
    asyncio.run(mw({"type": "http", "headers": headers}, receive, send))
    return called["app"], sent[0]["status"]


def test_middleware_rejects_large_content_length_without_calling_app():
    app_called, status = _run_middleware(100, [(b"content-length", b"1000")], [b""])
    assert status == 413 and not app_called


def test_middleware_rejects_chunked_body_over_limit():
    _, status = _run_middleware(100, [], [b"a" * 60, b"b" * 60])
    assert status == 413


def test_middleware_allows_small_body():
    _, status = _run_middleware(100, [(b"content-length", b"10")], [b"a" * 10])
    assert status == 200


# ── Through the real API ──────────────────────────────────────────────────────
def test_api_rejects_spoofed_upload(client, make_user):
    _, h = make_user()
    r = client.post("/api/v1/documents/upload", headers=h,
                    files={"file": ("invoice.pdf", b"<html>x</html>", "application/pdf")})
    assert r.status_code == 415


def test_api_rejects_oversize_upload(client, make_user, monkeypatch):
    monkeypatch.setattr(fv, "MAX_UPLOAD_BYTES", 1000)
    _, h = make_user()
    r = client.post("/api/v1/documents/upload", headers=h,
                    files={"file": ("big.pdf", PDF + b"0" * 5000, "application/pdf")})
    assert r.status_code == 413


def test_client_content_type_is_not_trusted(client, make_user):
    """A PDF uploaded with Content-Type text/html is stored and served as application/pdf."""
    from app.models.models import DocumentModel
    _, h = make_user(role="finance")
    r = client.post("/api/v1/documents/upload", headers=h,
                    files={"file": ("x.pdf", PDF, "text/html")})
    assert r.status_code == 200
    doc = DocumentModel.objects(id=r.json()["document_id"]).first()
    assert doc.content_type == "application/pdf"

    prev = client.get(f"/api/v1/documents/{doc.id}/preview", headers=h)
    assert prev.status_code == 200
    assert prev.headers["content-type"].startswith("application/pdf")
    assert prev.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in prev.headers["content-security-policy"]


def test_legacy_record_with_html_type_is_not_served_as_html(client, make_user, make_document, _isolate):
    owner, h = make_user()
    doc = make_document(owner, filename="old.pdf", storage=_isolate)
    _isolate.files[doc.file_id] = (b"<script>alert(1)</script>", "text/html")
    r = client.get(f"/api/v1/documents/{doc.id}/preview", headers=h)
    assert r.headers["content-type"].startswith("application/pdf")
    assert "text/html" not in r.headers["content-type"]


def test_source_upload_returns_415_not_500(client, make_user):
    from app.models.ingestion_source import IngestionSourceModel
    user, h = make_user(role="finance")
    src = IngestionSourceModel(type="scan", label="s", department="finance",
                               created_by=str(user.id), is_manual=True).save()
    r = client.post(f"/api/v1/ingestion-sources/{src.id}/upload", headers=h,
                    files={"file": ("scan.png", b"not a png", "image/png")})
    assert r.status_code == 415
