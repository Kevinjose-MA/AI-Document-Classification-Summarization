"""
Step 3: central document access policy, tested independently per endpoint.

Cast:
  owner        plain user who uploaded the finance document
  finance      member of the finance department (not the uploader)
  stranger     plain user, no relationship to the document
  legal        member of a different department
  admin        platform admin
"""
import numpy as np
import pytest
from bson import ObjectId

import app.api.documents as documents_api

SECRETS = ("Secret summary", "Confidential clause", "secret-public-id",
           "res.cloudinary.example", "doc.pdf")


@pytest.fixture
def cast(make_user, make_document, _isolate):
    owner, owner_h = make_user()
    _, finance_h = make_user(role="finance")
    _, stranger_h = make_user()
    _, legal_h = make_user(role="legal")
    _, admin_h = make_user(role="admin")
    doc = make_document(owner, department="finance", storage=_isolate)
    return {
        "doc": doc,
        "owner": owner_h, "finance": finance_h, "stranger": stranger_h,
        "legal": legal_h, "admin": admin_h,
    }


def _assert_no_leak(resp):
    body = resp.text
    for s in SECRETS:
        assert s not in body, f"leaked {s!r} in {resp.request.method} {resp.request.url}"


# ── Endpoint table: (method, path template, extra kwargs) ─────────────────────
READ_ENDPOINTS = [
    ("GET", "/api/v1/documents/{id}", {}),
    ("GET", "/api/v1/documents/{id}/preview", {}),
    ("GET", "/api/v1/documents/{id}/download", {}),
    ("GET", "/api/v1/documents/{id}/audit", {}),
]


@pytest.mark.parametrize("method,path,kw", READ_ENDPOINTS)
@pytest.mark.parametrize("who", ["stranger", "legal"])
def test_unrelated_users_get_404_and_no_metadata(client, cast, method, path, kw, who):
    r = client.request(method, path.format(id=cast["doc"].id), headers=cast[who], **kw)
    assert r.status_code == 404
    _assert_no_leak(r)


@pytest.mark.parametrize("method,path,kw", READ_ENDPOINTS)
@pytest.mark.parametrize("who", ["owner", "finance", "admin"])
def test_authorised_users_can_read(client, cast, method, path, kw, who):
    r = client.request(method, path.format(id=cast["doc"].id), headers=cast[who], **kw)
    assert r.status_code == 200


@pytest.mark.parametrize("method,path,kw", READ_ENDPOINTS)
def test_unauthenticated_gets_401_and_no_metadata(client, cast, method, path, kw):
    r = client.request(method, path.format(id=cast["doc"].id), **kw)
    assert r.status_code == 401
    _assert_no_leak(r)


@pytest.mark.parametrize("method,path,kw", READ_ENDPOINTS)
def test_forbidden_and_nonexistent_are_indistinguishable(client, cast, method, path, kw):
    hidden = client.request(method, path.format(id=cast["doc"].id), headers=cast["stranger"], **kw)
    missing = client.request(method, path.format(id=ObjectId()), headers=cast["stranger"], **kw)
    malformed = client.request(method, path.format(id="not-an-id"), headers=cast["stranger"], **kw)
    assert hidden.status_code == missing.status_code == malformed.status_code == 404
    assert hidden.json() == missing.json() == malformed.json()


def test_get_document_does_not_expose_storage_identifiers(client, cast):
    body = client.get(f"/api/v1/documents/{cast['doc'].id}", headers=cast["owner"]).json()
    for key in ("file_id", "file_url", "public_id", "storage_provider", "storage_path"):
        assert key not in body
    assert "res.cloudinary.example" not in str(body)


# ── PATCH ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("who,expected", [
    ("stranger", 404), ("legal", 404),      # cannot even see it
    ("owner", 403),                         # can see, but uploaders do not self-approve routing
    ("finance", 200), ("admin", 200),
])
def test_patch_authorisation(client, cast, who, expected):
    r = client.patch(f"/api/v1/documents/{cast['doc'].id}", json={"routing_status": "ready"},
                     headers=cast[who])
    assert r.status_code == expected
    cast["doc"].reload()
    assert cast["doc"].routing_status == ("ready" if expected == 200 else "review")


def test_patch_unauthenticated(client, cast):
    r = client.patch(f"/api/v1/documents/{cast['doc'].id}", json={"routing_status": "ready"})
    assert r.status_code == 401


# ── DELETE ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("who,expected", [
    ("stranger", 404), ("legal", 404),
    ("finance", 403),                       # department member can view but not delete
    ("owner", 200), ("admin", 200),
])
def test_delete_authorisation(client, cast, who, expected):
    r = client.delete(f"/api/v1/documents/{cast['doc'].id}", headers=cast[who])
    assert r.status_code == expected
    from app.models.models import DocumentModel
    still_there = DocumentModel.objects(id=cast["doc"].id).first() is not None
    assert still_there == (expected != 200)


# ── LIST ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("who,visible", [
    ("stranger", 0), ("legal", 0), ("owner", 1), ("finance", 1), ("admin", 1),
])
def test_list_scoping(client, cast, who, visible):
    r = client.get("/api/v1/documents", headers=cast[who])
    assert r.status_code == 200
    assert r.json()["total"] == visible


def test_list_dept_filter_cannot_widen_scope(client, cast):
    r = client.get("/api/v1/documents?dept=finance", headers=cast["legal"])
    assert r.json()["total"] == 0


# ── Org-wide audit log ────────────────────────────────────────────────────────
def test_audit_log_dept_param_cannot_widen_scope(client, cast):
    from app.models.models import AuditLogModel
    AuditLogModel(document_id=str(cast["doc"].id), filename="doc.pdf", event="ingested",
                  detail="Secret summary event").save()
    leaked = client.get("/api/v1/audit-log?dept=finance", headers=cast["legal"])
    assert leaked.status_code == 200 and leaked.json()["total"] == 0
    _assert_no_leak(leaked)
    ok = client.get("/api/v1/audit-log", headers=cast["finance"])
    assert ok.json()["total"] == 1


# ── Chat retrieval ────────────────────────────────────────────────────────────
@pytest.fixture
def fake_llm(monkeypatch, chat_enabled):
    prompts = []

    def _encode(texts, **kw):
        return np.ones((len(texts), 8), dtype=np.float32)

    def _complete(prompt, **kw):
        prompts.append(prompt)
        return "stub answer"

    monkeypatch.setattr(documents_api, "encode_texts", _encode)
    monkeypatch.setattr(documents_api, "generate_text_completion", _complete)
    return prompts


@pytest.mark.parametrize("who", ["stranger", "legal"])
def test_chat_never_retrieves_unauthorised_documents(client, cast, fake_llm, who):
    # Explicitly asking for the document by ID must not pull it into context.
    r = client.post("/api/v1/documents/chat", headers=cast[who],
                    json={"questions": ["what is confidential?"],
                          "document_ids": [str(cast["doc"].id)]})
    assert r.status_code == 404
    _assert_no_leak(r)
    assert fake_llm == []  # the LLM was never called with anything


def test_chat_without_ids_only_uses_own_scope(client, cast, fake_llm, make_user, make_document):
    other, other_h = make_user()
    mine = make_document(other, department="hr", filename="mine.pdf")
    r = client.post("/api/v1/documents/chat", headers=other_h,
                    json={"questions": ["anything?"]})
    assert r.status_code == 200
    joined = "\n".join(fake_llm)
    assert "mine.pdf" in joined
    assert "Confidential clause in doc.pdf" not in joined
    cited = {c["document_id"] for cs in r.json()["citations"] for c in cs}
    assert cited == {str(mine.id)}


def test_chat_authorised_user_gets_document_context(client, cast, fake_llm):
    r = client.post("/api/v1/documents/chat", headers=cast["finance"],
                    json={"questions": ["q"], "document_ids": [str(cast["doc"].id)]})
    assert r.status_code == 200
    assert any("Confidential clause in doc.pdf" in p for p in fake_llm)


def test_chat_malformed_document_ids_do_not_500(client, cast, fake_llm):
    r = client.post("/api/v1/documents/chat", headers=cast["finance"],
                    json={"questions": ["q"], "document_ids": ["not-an-id"]})
    assert r.status_code == 404


# ── Department membership via the departments list (not only legacy roles) ──
def test_departments_list_grants_membership(client, cast, make_user):
    _, h = make_user(role="user", departments=["finance"])
    assert client.get(f"/api/v1/documents/{cast['doc'].id}", headers=h).status_code == 200
