"""Step 9: PATCH validation and complete audit trail for routing changes."""
import pytest

from app.models.models import AuditLogModel


@pytest.fixture
def doc_and_reviewer(make_user, make_document):
    owner, _ = make_user()
    _, finance_h = make_user(role="finance")
    doc = make_document(owner, department="finance")
    return doc, finance_h


def _events(doc):
    return list(AuditLogModel.objects(document_id=str(doc.id)).order_by("timestamp"))


@pytest.mark.parametrize("body", [
    {"department": "mars"},
    {"department": "FINANCE "},
    {"routing_status": "locked"},          # system-only state
    {"routing_status": "escalated"},       # system-only state
    {"routing_status": "approved"},
    {"sensitivity": "top-secret"},
    {"status": "failed"},                  # system-managed, no longer client-settable
    {"user_id": "someone-else"},           # attempt to reassign ownership
    {"file_url": "https://evil.example/x"},
    {},                                    # nothing to change
])
def test_invalid_patch_bodies_rejected_without_change(client, doc_and_reviewer, body):
    doc, h = doc_and_reviewer
    r = client.patch(f"/api/v1/documents/{doc.id}", json=body, headers=h)
    assert r.status_code == 422
    doc.reload()
    assert doc.department == "finance" and doc.routing_status == "review"
    assert _events(doc) == []


def test_approve_records_reviewer_and_audit(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    r = client.patch(f"/api/v1/documents/{doc.id}", json={"routing_status": "ready"}, headers=h)
    assert r.status_code == 200 and r.json()["audited"] is True
    doc.reload()
    assert doc.routing_status == "ready" and doc.reviewed_by and doc.reviewed_at
    [ev] = _events(doc)
    assert ev.event == "reviewed" and ev.from_status == "review" and ev.to_status == "ready"
    assert ev.agent == "human" and ev.user_id == doc.reviewed_by


def test_reassignment_is_audited_with_from_to_and_reason(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    r = client.patch(f"/api/v1/documents/{doc.id}",
                     json={"department": "legal", "reason": "Contract clause dispute"}, headers=h)
    assert r.status_code == 200
    doc.reload()
    assert doc.department == "legal"
    assert doc.routing_status == "review"           # new department must review it
    [ev] = _events(doc)
    assert ev.event == "reassigned"
    assert ev.metadata["from"] == "finance" and ev.metadata["to"] == "legal"
    assert ev.metadata["reason"] == "Contract clause dispute"
    assert ev.metadata["actor_role"] == "finance"


def test_reassign_and_approve_together_produce_two_events(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    client.patch(f"/api/v1/documents/{doc.id}",
                 json={"department": "hr", "routing_status": "ready"}, headers=h)
    assert sorted(e.event for e in _events(doc)) == ["reassigned", "reviewed"]


def test_sensitivity_change_is_audited(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    client.patch(f"/api/v1/documents/{doc.id}", json={"sensitivity": "high"}, headers=h)
    [ev] = _events(doc)
    assert ev.event == "sensitivity_changed" and ev.metadata["to"] == "high"


def test_noop_patch_writes_nothing(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    r = client.patch(f"/api/v1/documents/{doc.id}", json={"department": "finance"}, headers=h)
    assert r.status_code == 200 and r.json()["message"] == "No change"
    assert _events(doc) == []


def test_after_reassignment_old_department_loses_routing_rights(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    client.patch(f"/api/v1/documents/{doc.id}", json={"department": "legal"}, headers=h)
    r = client.patch(f"/api/v1/documents/{doc.id}", json={"routing_status": "ready"}, headers=h)
    assert r.status_code == 404  # finance can no longer even see it


def test_audit_failure_is_logged_not_silent(client, doc_and_reviewer, monkeypatch, caplog):
    doc, h = doc_and_reviewer

    def boom(self, *a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(AuditLogModel, "save", boom)
    r = client.patch(f"/api/v1/documents/{doc.id}", json={"routing_status": "ready"}, headers=h)
    assert r.status_code == 200 and r.json()["audited"] is False
    assert any("Failed to write audit event" in rec.message for rec in caplog.records)


def test_reviewer_action_stops_ai_retries(client, doc_and_reviewer):
    doc, h = doc_and_reviewer
    doc.update(set__ai_status="unavailable")
    client.patch(f"/api/v1/documents/{doc.id}", json={"routing_status": "ready"}, headers=h)
    doc.reload()
    assert doc.ai_status == "manual"
