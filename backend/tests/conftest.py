"""
Test harness.

Guarantees, enforced before any application module is imported:
  * No real MongoDB: mongoengine is bound to an in-memory mongomock client and
    app.core.config.init_db is replaced with a no-op.
  * No network: every outbound socket connect and every DNS lookup raises.
    Tests that need DNS (SSRF tests) patch the resolver explicitly.
  * No .pyc files written into the (tracked) __pycache__ folders.
  * Extraction, OCR, LLM and file storage are replaced with in-memory fakes.
"""
import os
import sys
import socket
import pathlib

sys.dont_write_bytecode = True

# ── Environment: set BEFORE app import so load_dotenv() cannot override ──────
os.environ.update({
    "MONGO_URI": "mongodb://blocked.invalid:1/never-used",
    "DB_NAME": "pytest_db",
    "SECRET_KEY": "test-only-secret-key-not-for-production",
    "GEMINI_API": "test-key-not-real",
    "CLOUDINARY_CLOUD_NAME": "",
    "CLOUDINARY_API_KEY": "",
    "CLOUDINARY_API_SECRET": "",
    "ENABLE_ESCALATION_SCHEDULER": "false",
    "CORS_ORIGINS": "http://localhost:5173",
})
os.environ.pop("ENABLE_HACKRX_ENDPOINT", None)

from cryptography.fernet import Fernet  # noqa: E402

os.environ["CREDENTIAL_ENCRYPTION_KEY"] = Fernet.generate_key().decode()  # ephemeral, per run

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# ── Network guard ─────────────────────────────────────────────────────────────
_LOCAL = {"127.0.0.1", "::1", "localhost"}
_real_connect = socket.socket.connect


def _guarded_connect(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if host in _LOCAL:
        return _real_connect(self, address)
    raise RuntimeError(f"Network access is blocked in tests (attempted {address!r})")


def _blocked_getaddrinfo(*args, **kwargs):
    raise RuntimeError(f"DNS lookups are blocked in tests (attempted {args[:1]!r})")


socket.socket.connect = _guarded_connect
socket.getaddrinfo = _blocked_getaddrinfo
socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(
    RuntimeError("Network access is blocked in tests"))

# ── Database: in-memory mongomock ─────────────────────────────────────────────
import mongomock  # noqa: E402
import mongoengine  # noqa: E402

mongoengine.disconnect_all()
mongoengine.connect("pytest_db", alias="default", mongo_client_class=mongomock.MongoClient)

import app.core.config as _config  # noqa: E402

_config.init_db = lambda: None  # main.py imports init_db by name, so patch first

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app as fastapi_app  # noqa: E402
import app.api.auth as _auth  # noqa: E402

# Same scheme as production, minimum cost factor: keeps hashing real but fast in tests.
_auth.pwd_context.update(bcrypt_sha256__rounds=4)
from app.models.models import UserModel, DocumentModel, AuditLogModel, OrganizationModel  # noqa: E402
from app.models.ingestion_source import IngestionSourceModel  # noqa: E402


# ── In-memory fakes ───────────────────────────────────────────────────────────
class FakeStorage:
    def __init__(self):
        self.files = {}

    def save(self, file_bytes, filename, content_type="application/octet-stream"):
        fid = f"fake-{len(self.files) + 1}"
        self.files[fid] = (file_bytes, content_type)
        return fid

    def load(self, file_id):
        return self.files[file_id]

    def delete(self, file_id):
        self.files.pop(file_id, None)


def fake_extract(file_bytes, filename, enrich=True, email_context=None, departments=None):
    return {
        "clauses": [{"clause": f"Clause text of {filename}", "section": "1"}],
        "metadata": {
            "summary": {"purpose": f"Summary of {filename}", "key_points": [], "risks_or_implications": ""},
            "department": "finance",
            "sensitivity": "medium",
            "routing_status": "review",
            "confidence": 0.8,
            "document_type": "invoice",
            "risk_level": "low",
            "language": "english",
        },
    }


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Fresh DB and fakes for every test."""
    for model in (UserModel, DocumentModel, AuditLogModel, IngestionSourceModel, OrganizationModel):
        model.drop_collection()

    storage = FakeStorage()
    import app.services.storage as storage_mod
    import app.services.blob_storage as blob_mod
    import app.services.ingestion as ingestion_mod

    monkeypatch.setattr(storage_mod, "save", storage.save)
    monkeypatch.setattr(storage_mod, "load", storage.load)
    monkeypatch.setattr(blob_mod, "is_configured", lambda: False)
    monkeypatch.setattr(ingestion_mod, "extract_clauses_from_bytes", fake_extract)
    yield storage


@pytest.fixture
def client():
    with TestClient(fastapi_app) as c:
        yield c


@pytest.fixture
def chat_enabled(monkeypatch):
    """Chat is disabled in this build (app/core/features.py); tests of the preserved
    chat implementation switch it on for their own duration only."""
    from app.core import features
    monkeypatch.setattr(features, "CHAT_ENABLED", True)


@pytest.fixture
def make_user():
    """Create a user directly in the DB and return (user, auth_headers)."""
    from app.api.auth import hash_password, create_token

    counter = {"n": 0}

    def _make(role="user", departments=None, is_active=True, email=None, org_id=None):
        counter["n"] += 1
        n = counter["n"]
        user = UserModel(
            email=email or f"user{n}@example.test",
            password=hash_password("correct-horse-battery"),
            name=f"User {n}",
            username=f"user{n}",
            role=role,
            departments=departments or [],
            is_active=is_active,
            org_id=org_id,
        ).save()
        token = create_token(user.id, user.role)
        return user, {"Authorization": f"Bearer {token}"}

    return _make


@pytest.fixture
def make_document():
    """Insert a document record (and its fake file) directly."""

    def _make(owner, department="finance", filename="doc.pdf", storage=None, **extra):
        doc = DocumentModel(
            user_id=str(owner.id),
            filename=filename,
            file_hash=f"hash-{filename}-{owner.id}",
            file_size=10,
            content_type="application/pdf",
            department=department,
            sensitivity="medium",
            routing_status="review",
            status="ready",
            storage_provider="gridfs",
            file_id=None,
            public_id=f"secret-public-id-{filename}",
            file_url=f"https://res.cloudinary.example/secret/{filename}",
            summary={"purpose": f"Secret summary of {filename}"},
            clauses=[{"clause": f"Confidential clause in {filename}"}],
            **extra,
        )
        if storage is not None:
            doc.file_id = storage.save(b"%PDF-1.4 test", filename, "application/pdf")
        doc.save()
        return doc

    return _make
