"""Step 3 (continued): ingestion-source routes use department membership / ownership."""
from app.models.ingestion_source import IngestionSourceModel, SourceStatus, SourceType


def _source(creator, department="finance", type_=SourceType.SCAN):
    return IngestionSourceModel(
        type=type_, label="src", department=department, created_by=str(creator.id),
        status=SourceStatus.PENDING, is_manual=True,
    ).save()


def test_department_member_sees_own_department_source(client, make_user):
    creator, _ = make_user(role="finance")
    src = _source(creator)
    _, finance_h = make_user(role="finance")
    assert client.get(f"/api/v1/ingestion-sources/{src.id}", headers=finance_h).status_code == 200


def test_other_department_cannot_access_source(client, make_user):
    creator, _ = make_user(role="finance")
    src = _source(creator)
    _, legal_h = make_user(role="legal")
    assert client.get(f"/api/v1/ingestion-sources/{src.id}", headers=legal_h).status_code == 403
    listed = client.get("/api/v1/ingestion-sources/", headers=legal_h).json()
    assert all(s["id"] != str(src.id) for s in listed)


def test_email_source_is_private_even_from_admin(client, make_user):
    owner, owner_h = make_user(role="finance")
    src = _source(owner, type_=SourceType.EMAIL)
    _, admin_h = make_user(role="admin")
    _, colleague_h = make_user(role="finance")
    assert client.get(f"/api/v1/ingestion-sources/{src.id}", headers=owner_h).status_code == 200
    assert client.get(f"/api/v1/ingestion-sources/{src.id}", headers=admin_h).status_code == 404
    assert client.get(f"/api/v1/ingestion-sources/{src.id}", headers=colleague_h).status_code == 404


def test_plain_user_cannot_create_department_source(client, make_user):
    _, h = make_user()
    r = client.post("/api/v1/ingestion-sources/", headers=h,
                    json={"type": "scan", "label": "x", "department": "finance"})
    assert r.status_code == 403


def test_member_cannot_create_source_for_other_department(client, make_user):
    _, h = make_user(role="finance")
    r = client.post("/api/v1/ingestion-sources/", headers=h,
                    json={"type": "scan", "label": "x", "department": "legal"})
    assert r.status_code == 403


def test_member_creates_source_for_own_department(client, make_user):
    _, h = make_user(role="finance")
    r = client.post("/api/v1/ingestion-sources/", headers=h,
                    json={"type": "scan", "label": "x", "department": "finance"})
    assert r.status_code == 201 and r.json()["department"] == "finance"


def test_admin_cannot_create_source_for_unknown_department(client, make_user):
    _, h = make_user(role="admin")
    r = client.post("/api/v1/ingestion-sources/", headers=h,
                    json={"type": "scan", "label": "x", "department": "mars"})
    assert r.status_code == 422


def test_plain_user_can_still_create_personal_email_source(client, make_user):
    _, h = make_user()
    r = client.post("/api/v1/ingestion-sources/", headers=h,
                    json={"type": "email", "label": "my inbox", "department": "anything"})
    assert r.status_code == 201 and r.json()["department"] == "general"
