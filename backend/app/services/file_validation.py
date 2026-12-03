"""
Upload validation applied to EVERY ingestion path (manual upload, ingestion
sources, cloud links, email attachments) via ingestion.ingest_file.

Checks:
  * size cap (MAX_UPLOAD_MB, default 25 MB)
  * extension allowlist limited to formats the extractor really parses
  * content signature ("magic bytes") must match the extension
  * DOCX: safe ZIP inspection — entry count, total declared uncompressed size,
    per-entry compression ratio (zip-bomb), encrypted entries, path traversal names,
    and required OOXML parts
  * the stored/served Content-Type is derived from the validated type, never from the
    client-supplied header (prevents e.g. text/html being served inline later)

The client's filename and Content-Type are treated as untrusted hints only.
"""
import io
import os
import zipfile
from dataclasses import dataclass

from fastapi import HTTPException, UploadFile

MAX_UPLOAD_MB = float(os.getenv("MAX_UPLOAD_MB", "25"))
MAX_UPLOAD_BYTES = int(MAX_UPLOAD_MB * 1024 * 1024)

# DOCX (ZIP) limits
DOCX_MAX_ENTRIES = 2000
DOCX_MAX_UNCOMPRESSED_BYTES = int(os.getenv("DOCX_MAX_UNCOMPRESSED_MB", "200")) * 1024 * 1024
DOCX_MAX_RATIO = 100  # uncompressed / compressed, per entry

CANONICAL_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".eml": "message/rfc822",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
ALLOWED_EXTENSIONS = frozenset(CANONICAL_CONTENT_TYPES)

# Formats users have tried that the extractor cannot parse yet: explicit, honest 415.
_KNOWN_UNSUPPORTED = {".doc", ".xls", ".xlsx"}

_BINARY_SIGNATURES = (b"%PDF-", b"PK\x03\x04", b"MZ", b"\x7fELF", b"\x89PNG", b"\xff\xd8\xff",
                      b"GIF8", b"\xd0\xcf\x11\xe0")


@dataclass(frozen=True)
class ValidatedFile:
    extension: str
    content_type: str
    size: int


def _reject(status: int, detail: str):
    raise HTTPException(status_code=status, detail=detail)


async def read_upload_limited(upload: UploadFile, limit: int = None) -> bytes:
    """Read an UploadFile in chunks and stop as soon as the limit is exceeded."""
    limit = MAX_UPLOAD_BYTES if limit is None else limit
    chunks, total = [], 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            _reject(413, f"File too large. Maximum size is {MAX_UPLOAD_MB:g} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _looks_textual(data: bytes) -> bool:
    head = data[:8192]
    if b"\x00" in head:
        return False
    if any(head.startswith(sig) for sig in _BINARY_SIGNATURES):
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as e:
        # tolerate a multi-byte character cut at the 8 KB boundary
        if e.start < len(head) - 4:
            return False
    return True


def _check_docx(data: bytes) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        _reject(415, "File content does not match a .docx document.")
    with zf:
        infos = zf.infolist()
        if len(infos) > DOCX_MAX_ENTRIES:
            _reject(415, "DOCX archive has too many entries.")
        names = set()
        total_uncompressed = 0
        for info in infos:
            name = info.filename
            if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                _reject(415, "DOCX archive contains unsafe paths.")
            if info.flag_bits & 0x1:
                _reject(415, "Encrypted DOCX files are not supported.")
            total_uncompressed += info.file_size
            if total_uncompressed > DOCX_MAX_UNCOMPRESSED_BYTES:
                _reject(415, "DOCX archive expands beyond the allowed size.")
            if info.file_size > 1024 * 1024 and info.compress_size and \
                    info.file_size / info.compress_size > DOCX_MAX_RATIO:
                _reject(415, "DOCX archive has a suspicious compression ratio.")
            names.add(name)
        # Python's zipfile stops decompressing each entry at its declared file_size
        # and verifies the CRC, so the declared sizes checked above bound the real work.
        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            _reject(415, "File content does not match a .docx document.")


def _check_eml(data: bytes) -> None:
    if not _looks_textual(data):
        _reject(415, "File content does not match an .eml message.")
    head = data[:4096].decode("utf-8", errors="ignore").lower()
    if not any(h in head for h in ("\nfrom:", "\nsubject:", "\nmime-version:", "\nreceived:",
                                   "\nto:", "\ndate:", "\nmessage-id:")) and \
            not head.startswith(("from:", "subject:", "mime-version:", "received:", "to:",
                                 "date:", "message-id:", "return-path:", "delivered-to:")):
        _reject(415, "File content does not match an .eml message.")


def validate_file(file_bytes: bytes, filename: str) -> ValidatedFile:
    if file_bytes is None or len(file_bytes) == 0:
        _reject(400, "Empty file.")
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        _reject(413, f"File too large. Maximum size is {MAX_UPLOAD_MB:g} MB.")

    ext = os.path.splitext((filename or "").strip().lower())[1]
    if ext in _KNOWN_UNSUPPORTED:
        _reject(415, f"{ext} files are not supported yet. Convert to PDF or DOCX and upload again.")
    if ext not in ALLOWED_EXTENSIONS:
        _reject(415, f"Unsupported file type. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}")

    head = file_bytes[:1024]
    if ext == ".pdf":
        if b"%PDF-" not in head:
            _reject(415, "File content does not match a PDF document.")
    elif ext == ".png":
        if not file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            _reject(415, "File content does not match a PNG image.")
    elif ext in (".jpg", ".jpeg"):
        if not file_bytes.startswith(b"\xff\xd8\xff"):
            _reject(415, "File content does not match a JPEG image.")
    elif ext == ".docx":
        _check_docx(file_bytes)
    elif ext in (".txt", ".csv"):
        if not _looks_textual(file_bytes):
            _reject(415, f"File content does not match a {ext} text file.")
    elif ext == ".eml":
        _check_eml(file_bytes)

    return ValidatedFile(extension=ext, content_type=CANONICAL_CONTENT_TYPES[ext],
                         size=len(file_bytes))
