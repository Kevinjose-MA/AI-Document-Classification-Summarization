"""Per-organization departments: configuration API, validation, classifier and isolation."""
import pytest

from app.models.models import OrganizationModel
from app.services import extractor as ex
from app.services.departments import default_departments

HOSPITAL = [
    {"key": "pharmacy", "label": "Pharmacy", "responsibility": "medicine purchase, stock and prescriptions",
     "keywords": ["drug", "tablet", "prescription"]},
    {"key": "billing", "label": "Billing", "responsibility": "patient bills, insurance claims and payments",
     "keywords": ["invoice", "claim"]},
    {"key": "general", "label": "Front Office", "responsibility": "everything else"},
]


@pytest.fixture
def org(make_user):
    o = OrganizationModel(name="City Hospital").save()
    admin, h = make_user(role="admin", org_id=str(o.id))
    return o, admin, h


def test_new_org_gets_default_departments(client, org):
    _, _, h = org
    body = client.get("/api/v1/org", headers=h).json()
    assert body["name"] == "City Hospital" and body["is_default"] is True
    assert [d["key"] for d in body["departments"]] == [d["key"] for d in default_departments()]


def test_admin_replaces_departments(client, org):
    o, _, h = org
    r = client.put("/api/v1/org/departments", json={"departments": HOSPITAL}, headers=h)
    assert r.status_code == 200, r.text
    assert [d["key"] for d in client.get("/api/v1/org", headers=h).json()["departments"]] == \
        ["pharmacy", "billing", "general"]


@pytest.mark.parametrize("bad, msg", [
    ([d for d in HOSPITAL if d["key"] != "general"], "general"),
    (HOSPITAL + [{"key": "Bad Key", "responsibility": "x"}], "Invalid key"),
    (HOSPITAL + [{"key": "billing", "responsibility": "dup"}], "Duplicate"),
    (HOSPITAL + [{"key": "audit", "responsibility": ""}], "responsible"),
    ([], "at least one"),
])
def test_invalid_configurations_rejected(client, org, bad, msg):
    _, _, h = org
    r = client.put("/api/v1/org/departments", json={"departments": bad}, headers=h)
    assert r.status_code == 422 and msg in r.text


def test_only_org_admins_can_edit(client, org, make_user):
    o, _, _ = org
    _, member_h = make_user(org_id=str(o.id))
    assert client.put("/api/v1/org/departments", json={"departments": HOSPITAL},
                      headers=member_h).status_code == 403
    _, legacy_admin_h = make_user(role="admin")             # pre-migration account, no org
    assert client.put("/api/v1/org/departments", json={"departments": HOSPITAL},
                      headers=legacy_admin_h).status_code == 404


def test_removing_a_department_in_use_is_refused(client, org, make_document):
    o, admin, h = org
    make_document(admin, department="finance", org_id=str(o.id))
    r = client.put("/api/v1/org/departments", json={"departments": HOSPITAL}, headers=h)
    assert r.status_code == 409 and r.json()["detail"]["in_use"]["finance"]["documents"] == 1


def test_users_documents_and_sources_use_the_org_list(client, org, make_user, make_document):
    o, admin, h = org
    client.put("/api/v1/org/departments", json={"departments": HOSPITAL}, headers=h)
    member, _ = make_user(org_id=str(o.id))
    assert client.patch(f"/api/v1/auth/users/{member.id}", json={"departments": ["pharmacy"]},
                        headers=h).status_code == 200
    assert client.patch(f"/api/v1/auth/users/{member.id}", json={"departments": ["finance"]},
                        headers=h).status_code == 400
    doc = make_document(admin, department="general", org_id=str(o.id))
    assert client.patch(f"/api/v1/documents/{doc.id}", json={"department": "billing"},
                        headers=h).status_code == 200
    assert client.patch(f"/api/v1/documents/{doc.id}", json={"department": "legal"},
                        headers=h).status_code == 422
    assert client.post("/api/v1/ingestion-sources/", headers=h, json={
        "type": "scan", "label": "Pharmacy scanner", "department": "pharmacy"}).status_code == 201


def test_other_orgs_keep_their_own_departments(client, org, make_user):
    _, _, h = org
    client.put("/api/v1/org/departments", json={"departments": HOSPITAL}, headers=h)
    other = OrganizationModel(name="Other").save()
    _, other_h = make_user(role="admin", org_id=str(other.id))
    assert client.get("/api/v1/org", headers=other_h).json()["is_default"] is True


def test_reset_restores_defaults(client, org):
    _, _, h = org
    client.put("/api/v1/org/departments", json={"departments": HOSPITAL}, headers=h)
    assert client.post("/api/v1/org/departments/reset", headers=h).json()["is_default"] is True


def test_upload_classifies_with_the_uploaders_departments(client, org, monkeypatch):
    import app.services.ingestion as ingestion_mod
    o, _, h = org
    stub = ingestion_mod.extract_clauses_from_bytes            # conftest's fake extractor
    client.put("/api/v1/org/departments", json={"departments": HOSPITAL}, headers=h)
    seen = {}
    def capture(*a, departments=None, **k):
        seen["keys"] = [d["key"] for d in departments]
        return stub(*a, **k)
    monkeypatch.setattr(ingestion_mod, "extract_clauses_from_bytes", capture)
    r = client.post("/api/v1/documents/upload", headers=h,
                files={"file": ("p.pdf", b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n", "application/pdf")})
    assert r.status_code == 200, r.text
    assert seen["keys"] == ["pharmacy", "billing", "general"]


# ── classifier with a custom configuration ──

def test_classifier_prompt_and_allowlist_follow_the_config(monkeypatch):
    prompts = []
    monkeypatch.setattr(ex, "generate_text_completion", lambda p, **k: prompts.append(p) or "pharmacy")
    r = ex.classify_department("Please supply 500 tablet strips per the prescription list.", "req.pdf", HOSPITAL)
    assert r["department"] == "pharmacy" and r["method"] == "llm"
    assert "- pharmacy: medicine purchase, stock and prescriptions" in prompts[0]
    assert "- finance:" not in prompts[0]
    assert r["keyword_scores"] == {"pharmacy": 2}


def test_classifier_rejects_departments_outside_the_config(monkeypatch):
    monkeypatch.setattr(ex, "generate_text_completion", lambda p, **k: "finance")
    r = ex.classify_department("Some unrelated notice text for everyone.", "n.pdf", HOSPITAL)
    assert r["department"] == "general" and r["method"] == "default"


def test_resume_rule_needs_an_hr_department(monkeypatch):
    monkeypatch.setattr(ex, "generate_text_completion", lambda p, **k: "general")
    cv = "Curriculum Vitae\nExperience\nEducation\nSkills\nWorked at a company for five years."
    assert ex.classify_department(cv, "cv.pdf")["method"] == "document_type"
    assert ex.classify_department(cv, "cv.pdf", HOSPITAL)["method"] != "document_type"
