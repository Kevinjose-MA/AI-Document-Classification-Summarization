"""
Regression tests for the production fixes:
  - unhandled exceptions return a generic JSON 500 that keeps CORS headers and leaks nothing
  - pagination parameters are validated (page >= 1, 1 <= per_page <= 100) instead of crashing
  - the embedding stack (torch / transformers / sentence-transformers) is not imported at
    startup, and the semantic model itself is unchanged when it is loaded
"""
import logging
import os
import subprocess
import sys
import textwrap

import pytest

from app.api import documents as documents_api
from app.core.errors import GENERIC_500_BODY
from app.services import embeddings

API = "/api/v1"
ALLOWED_ORIGIN = "http://localhost:5173"          # CORS_ORIGINS in tests/conftest.py
# Stand-ins for internal details a driver error might carry (not credential-shaped).
SENSITIVE = "db-internal.example.invalid:27017/prod"
SECRET_MARKER = "do-not-leak-7f3a9c"


# ── Catch-all 500 handler ────────────────────────────────────────────────────

@pytest.fixture
def exploding_stats(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError(f"driver failure while talking to {SENSITIVE} (marker {SECRET_MARKER})")
    monkeypatch.setattr(documents_api, "_compute_stats", boom)


def test_unhandled_exception_returns_generic_json_500_with_cors(client, make_user, exploding_stats):
    _, h = make_user()
    r = client.get(f"{API}/documents/stats", headers={**h, "Origin": ALLOWED_ORIGIN})
    assert r.status_code == 500
    assert r.json() == GENERIC_500_BODY
    # The browser can read this response, so the UI shows a real error instead of "Network Error".
    assert r.headers.get("access-control-allow-origin") == ALLOWED_ORIGIN


def test_500_body_and_logs_never_contain_exception_details(client, make_user, exploding_stats, caplog):
    _, h = make_user()
    with caplog.at_level(logging.DEBUG):
        r = client.get(f"{API}/documents/stats", headers={**h, "Origin": ALLOWED_ORIGIN})
    for leaked in (SENSITIVE, SECRET_MARKER, "driver failure", "RuntimeError", "Traceback", "documents.py"):
        assert leaked not in r.text
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "RuntimeError" in log_text and "/api/v1/documents/stats" in log_text   # useful for operators
    assert SENSITIVE not in log_text and SECRET_MARKER not in log_text               # but no secrets


def test_disallowed_origin_still_gets_no_cors_header_on_500(client, make_user, exploding_stats):
    _, h = make_user()
    r = client.get(f"{API}/documents/stats", headers={**h, "Origin": "https://evil.example"})
    assert r.status_code == 500
    assert "access-control-allow-origin" not in r.headers          # CORS policy is not widened


def test_http_exceptions_are_unchanged(client, make_user):
    _, h = make_user()
    r = client.get(f"{API}/documents/0123456789abcdef01234567", headers={**h, "Origin": ALLOWED_ORIGIN})
    assert r.status_code == 404 and r.json()["detail"] != GENERIC_500_BODY["detail"]
    assert client.get(f"{API}/documents").status_code == 401


# ── Pagination validation ────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/documents", "/audit-log"])
@pytest.mark.parametrize("query", ["page=0", "page=-1", "per_page=0", "per_page=-5", "per_page=101"])
def test_invalid_pagination_is_rejected_with_422(client, make_user, path, query):
    _, h = make_user(role="admin")
    r = client.get(f"{API}{path}?{query}", headers={**h, "Origin": ALLOWED_ORIGIN})
    assert r.status_code == 422                     # previously a ZeroDivisionError -> CORS-less 500
    assert r.headers.get("access-control-allow-origin") == ALLOWED_ORIGIN


@pytest.mark.parametrize("path", ["/documents", "/audit-log"])
@pytest.mark.parametrize("query", ["page=1&per_page=1", "page=3&per_page=10", "per_page=100"])
def test_valid_pagination_is_accepted(client, make_user, path, query):
    _, h = make_user(role="admin")
    assert client.get(f"{API}{path}?{query}", headers=h).status_code == 200


# ── Lazy embedding stack ─────────────────────────────────────────────────────

def test_app_startup_does_not_import_torch_or_sentence_transformers():
    """Import the app in a clean interpreter (this test process may already have torch)."""
    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = textwrap.dedent("""
        import os, secrets, sys
        from cryptography.fernet import Fernet
        os.environ.update(DOTENV_DISABLE="1", MONGO_URI="mongodb://startup-check.invalid:1/x",
                          DB_NAME="startup_check", SECRET_KEY=secrets.token_urlsafe(48),
                          CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
        import app.main  # what uvicorn imports on Render
        heavy = [m for m in ("torch", "transformers", "sentence_transformers") if m in sys.modules]
        print("HEAVY=" + ",".join(heavy))
    """)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MONGO_", "SECRET_", "GEMINI_"))}
    out = subprocess.run([sys.executable, "-c", code], cwd=backend_dir, env=env,
                         capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-2000:]
    assert "HEAVY=\n" in out.stdout or out.stdout.strip().endswith("HEAVY="), out.stdout


def test_embedding_model_loads_lazily_and_unchanged(monkeypatch):
    loaded = []

    class FakeSentenceTransformer:
        def __init__(self, name):
            loaded.append(name)

        def encode(self, texts, **kwargs):
            return [[float(len(t))] for t in texts]

    fake_module = type(sys)("sentence_transformers")
    fake_module.SentenceTransformer = FakeSentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)
    embeddings.get_embedding_model.cache_clear()
    try:
        assert embeddings.encode_texts(["ab", "abcd"]) == [[2.0], [4.0]]
        embeddings.encode_texts(["again"])
        assert loaded == ["sentence-transformers/all-MiniLM-L12-v2"]   # same model, loaded once
    finally:
        embeddings.get_embedding_model.cache_clear()


# ── Document chat disabled for this version ─────────────────────────────────

from app.core import features as features_module

CHAT_URL = f"{API}/documents/chat"
CHAT_GONE = {"detail": "Document chat is disabled in this version."}
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


@pytest.fixture
def chat_must_not_run(monkeypatch):
    """Fail loudly if anything behind the chat gate (helpers, quota, LLM, embeddings) runs."""
    def forbidden(name):
        def _f(*a, **k):
            raise AssertionError(f"{name} ran although chat is disabled")
        return _f
    for name in ("_query_user_documents", "_prepare_chat_context", "_search_relevant_contexts",
                 "generate_text_completion", "encode_texts"):
        monkeypatch.setattr(documents_api, name, forbidden(name))
    monkeypatch.setattr(documents_api.rate_limiter, "check_question_quota", forbidden("question quota"))
    monkeypatch.setattr(embeddings, "get_embedding_model", forbidden("embedding model"))


def test_chat_is_disabled_by_default():
    assert features_module.CHAT_ENABLED is False


@pytest.mark.parametrize("who", ["anonymous", "user", "admin"])
@pytest.mark.parametrize("body", [{"questions": ["what is due?"]}, {}, {"questions": "not-a-list"}])
def test_chat_endpoint_returns_410_for_everyone(client, make_user, chat_must_not_run, who, body):
    headers = {"Origin": ALLOWED_ORIGIN}
    if who != "anonymous":
        headers.update(make_user(role="admin" if who == "admin" else "finance")[1])
    r = client.post(CHAT_URL, headers=headers, json=body)
    assert r.status_code == 410
    assert r.json() == CHAT_GONE
    assert r.headers.get("access-control-allow-origin") == ALLOWED_ORIGIN


def test_chat_endpoint_hidden_from_api_schema(client):
    assert "/api/v1/documents/chat" not in client.get("/openapi.json").json()["paths"]


def test_chat_can_be_re_enabled(client, make_user, chat_enabled, monkeypatch):
    monkeypatch.setattr(documents_api, "_query_user_documents", lambda *a, **k: [])
    _, h = make_user()
    r = client.post(CHAT_URL, headers=h, json={"questions": ["q"]})
    assert r.status_code == 404          # reached the preserved implementation (no documents)


def test_document_workflow_never_needs_the_embedding_model(client, make_user, monkeypatch):
    """Upload, list, view, preview, download and audit history work without chat/embeddings."""
    def forbidden(*a, **k):
        raise AssertionError("embedding model loaded by a normal document workflow")
    monkeypatch.setattr(embeddings, "get_embedding_model", forbidden)
    monkeypatch.setattr(embeddings, "get_tokenizer", forbidden)
    monkeypatch.setattr(documents_api, "encode_texts", forbidden)

    _, h = make_user(role="admin")
    up = client.post(f"{API}/documents/upload", headers=h,
                     files={"file": ("workflow.pdf", PDF, "application/pdf")})
    assert up.status_code == 200, up.text
    doc_id = up.json()["document_id"]

    listing = client.get(f"{API}/documents?page=1&per_page=10", headers=h)
    assert listing.status_code == 200
    assert doc_id in {d["id"] for d in listing.json()["results"]}
    assert client.get(f"{API}/documents/{doc_id}", headers=h).status_code == 200
    assert client.get(f"{API}/documents/{doc_id}/preview", headers=h).status_code == 200
    assert client.get(f"{API}/documents/{doc_id}/download", headers=h).status_code == 200
    assert client.get(f"{API}/audit-log", headers=h).status_code == 200
