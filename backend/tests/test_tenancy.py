"""Multi-tenancy: an organization never sees or changes another organization's data."""
import pytest

from app.models.models import AuditLogModel, DocumentModel, UserModel

ORG_A, ORG_B = "a" * 24, "b" * 24
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


@pytest.fixture
def two_orgs(make_user, make_document):
    admin_a, ha = make_user(role="admin", org_id=ORG_A)
    admin_b, hb = make_user(role="admin", org_id=ORG_B)
    doc_a = make_document(admin_a, filename="a.pdf", org_id=ORG_A)
    return admin_a, ha, admin_b, hb, doc_a


def test_document_of_other_org_is_invisible(client, two_orgs):
    _, ha, _, hb, doc_a = two_orgs
    assert client.get(f"/api/v1/documents/{doc_a.id}", headers=ha).status_code == 200
    assert client.get(f"/api/v1/documents/{doc_a.id}", headers=hb).status_code == 404
    assert client.get("/api/v1/documents", headers=hb).json()["total"] == 0
    assert client.patch(f"/api/v1/documents/{doc_a.id}", json={"routing_status": "ready"},
                        headers=hb).status_code == 404
    assert client.delete(f"/api/v1/documents/{doc_a.id}", headers=hb).status_code == 404
    stats = client.get("/api/v1/documents/stats", headers=hb).json()
    assert "a.pdf" not in str(stats)


def test_pre_migration_documents_are_invisible_to_tenants(client, make_user, make_document, two_orgs):
    legacy_owner, _ = make_user()
    legacy = make_document(legacy_owner, filename="legacy.pdf")
    _, ha, _, _, _ = two_orgs
    assert client.get(f"/api/v1/documents/{legacy.id}", headers=ha).status_code == 404


def test_upload_inherits_uploader_org_and_audit_is_scoped(client, two_orgs):
    _, ha, _, hb, _ = two_orgs
    r = client.post("/api/v1/documents/upload", headers=ha,
                    files={"file": ("x.pdf", PDF, "application/pdf")})
    assert r.status_code == 200
    doc = DocumentModel.objects(id=r.json()["document_id"]).first()
    assert doc.org_id == ORG_A
    assert {l.org_id for l in AuditLogModel.objects(document_id=str(doc.id))} == {ORG_A}
    log_b = client.get("/api/v1/audit-log", headers=hb).json()
    assert log_b["total"] == 0
    assert client.get("/api/v1/audit-log", headers=ha).json()["total"] >= 1


def test_admin_manages_only_own_org_users(client, two_orgs):
    admin_a, ha, admin_b, hb, _ = two_orgs
    assert [u["email"] for u in client.get("/api/v1/auth/users", headers=hb).json()] == [admin_b.email]
    assert client.patch(f"/api/v1/auth/users/{admin_a.id}", json={"is_active": False},
                        headers=hb).status_code == 404
    assert client.delete(f"/api/v1/auth/users/{admin_a.id}", headers=hb).status_code == 404


def test_admin_adds_user_into_own_org(client, two_orgs):
    _, ha, _, _, doc_a = two_orgs
    r = client.post("/api/v1/auth/users", headers=ha, json={
        "email": "clerk@example.test", "password": "temporary-pw", "name": "Clerk",
        "departments": ["finance"]})
    assert r.status_code == 201
    clerk = UserModel.objects(email="clerk@example.test").first()
    assert clerk.org_id == ORG_A and clerk.role == "user"
    login = client.post("/api/v1/auth/login", json={"email": "clerk@example.test", "password": "temporary-pw"})
    h = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.post("/api/v1/auth/change-password", headers=h, json={
        "current_password": "temporary-pw", "new_password": "clerk-own-pw"}).status_code == 200
    assert client.get(f"/api/v1/documents/{doc_a.id}", headers=h).status_code == 200   # finance doc


def test_non_admin_cannot_add_users(client, make_user):
    _, h = make_user(org_id=ORG_A)
    r = client.post("/api/v1/auth/users", headers=h, json={
        "email": "x@example.test", "password": "temporary-pw", "name": "X"})
    assert r.status_code == 403


def test_last_admin_rule_is_per_org(client, two_orgs):
    admin_a, ha, _, _, _ = two_orgs
    # admin_b exists in another org, but admin_a is still the last admin of org A
    assert client.patch(f"/api/v1/auth/users/{admin_a.id}", json={"role": "user"},
                        headers=ha).status_code == 409


def test_sources_are_scoped_to_org(client, two_orgs):
    _, ha, _, hb, _ = two_orgs
    r = client.post("/api/v1/ingestion-sources/", headers=ha,
                    json={"type": "scan", "label": "Front desk scanner", "department": "finance"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert client.get(f"/api/v1/ingestion-sources/{sid}", headers=hb).status_code == 404
    assert client.get("/api/v1/ingestion-sources/", headers=hb).json() == []
    assert len(client.get("/api/v1/ingestion-sources/", headers=ha).json()) == 1


def test_migration_moves_legacy_data_into_one_org(client, make_user, make_document):
    from scripts.migrate_to_orgs import migrate
    from app.models.models import OrganizationModel
    owner, h = make_user(role="admin")
    doc = make_document(owner, filename="old.pdf")
    tenant_owner, _ = make_user(org_id=ORG_B)
    assert migrate("Old Co")["documents"] >= 1 and doc.reload().org_id is None   # dry run writes nothing
    result = migrate("Old Co", apply=True)
    org_id = result["organization_id"]
    assert OrganizationModel.objects(id=org_id).first().name == "Old Co"
    assert doc.reload().org_id == org_id and owner.reload().org_id == org_id
    assert tenant_owner.reload().org_id == ORG_B          # existing tenants untouched
    login = client.post("/api/v1/auth/login", json={"email": owner.email, "password": "correct-horse-battery"})
    h = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get(f"/api/v1/documents/{doc.id}", headers=h).status_code == 200
    assert all(v == 0 for k, v in migrate("Again", apply=True).items() if k != "organization_id")
