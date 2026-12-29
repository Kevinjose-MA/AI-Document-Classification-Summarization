"""Sign-up creates a new organization (registrant = its admin) and can never join or
privilege into an existing one; first-admin bootstrap is controlled."""
import pytest

from app.models.models import OrganizationModel, UserModel
from scripts.create_admin import BootstrapError, bootstrap_admin


def _register(client, **extra):
    body = {"name": "New Person", "email": "new@example.test", "password": "long-enough-pw",
            "organization": "Acme Hospital"}
    body.update(extra)
    return client.post("/api/v1/auth/register", json=body)


def test_register_creates_organization_with_registrant_as_admin(client):
    r = _register(client)
    assert r.status_code == 200
    assert r.json()["user"]["organization"] == "Acme Hospital"
    u = UserModel.objects(email="new@example.test").first()
    assert u.role == "admin" and u.org_id
    assert OrganizationModel.objects(id=u.org_id).first().name == "Acme Hospital"


def test_register_requires_organization_name(client):
    body = {"name": "N", "email": "x@example.test", "password": "long-enough-pw"}
    assert client.post("/api/v1/auth/register", json=body).status_code == 422


@pytest.mark.parametrize("injected", [
    {"role": "admin"},
    {"role": "ADMIN"},
    {"role": "finance"},
    {"departments": ["finance", "hr"]},
    {"role": "admin", "is_active": True, "departments": ["legal"]},
    {"org_id": "000000000000000000000001"},
])
def test_register_ignores_privilege_fields(client, injected, make_user):
    existing, _ = make_user(org_id="000000000000000000000001")
    r = _register(client, **injected)
    assert r.status_code == 200
    u = UserModel.objects(email="new@example.test").first()
    assert u.role == "admin" and list(u.departments) == []
    assert u.org_id != existing.org_id, "sign-up must never join an existing organization"


def test_registered_admin_sees_only_own_organization(client, make_user):
    make_user(email="someone-else@example.test")
    token = _register(client).json()["token"]
    r = client.get("/api/v1/auth/users", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert [u["email"] for u in r.json()] == ["new@example.test"]


def test_register_rejects_short_password(client):
    assert _register(client, password="short").status_code == 422


def test_admin_assigns_department(client, make_user):
    _, admin_h = make_user(role="admin")
    target, _ = make_user()
    r = client.patch(f"/api/v1/auth/users/{target.id}", json={"departments": ["finance"]},
                     headers=admin_h)
    assert r.status_code == 200
    target.reload()
    assert list(target.departments) == ["finance"]


def test_admin_cannot_assign_unknown_department(client, make_user):
    _, admin_h = make_user(role="admin")
    target, _ = make_user()
    r = client.patch(f"/api/v1/auth/users/{target.id}", json={"departments": ["mars"]},
                     headers=admin_h)
    assert r.status_code == 400


def test_operations_role_no_longer_crashes(client, make_user):
    """Previously the model's role choices lacked 'operations' -> 500."""
    _, admin_h = make_user(role="admin")
    target, _ = make_user()
    r = client.patch(f"/api/v1/auth/users/{target.id}", json={"role": "operations"}, headers=admin_h)
    assert r.status_code == 200


def test_non_admin_cannot_assign_departments(client, make_user):
    _, user_h = make_user()
    target, _ = make_user()
    r = client.patch(f"/api/v1/auth/users/{target.id}", json={"role": "admin"}, headers=user_h)
    assert r.status_code == 403


def test_last_admin_cannot_demote_or_delete_self(client, make_user):
    admin, admin_h = make_user(role="admin")
    assert client.patch(f"/api/v1/auth/users/{admin.id}", json={"role": "user"},
                        headers=admin_h).status_code == 409
    assert client.patch(f"/api/v1/auth/users/{admin.id}", json={"is_active": False},
                        headers=admin_h).status_code == 409
    assert client.delete(f"/api/v1/auth/users/{admin.id}", headers=admin_h).status_code == 409


# ── Bootstrap script ──────────────────────────────────────────────────────────
def test_bootstrap_creates_first_admin():
    user, action = bootstrap_admin("Root@Example.test", "Root", "a-very-long-password")
    assert action == "created"
    assert user.role == "admin" and user.email == "root@example.test"


def test_bootstrap_refuses_when_admin_exists(make_user):
    make_user(role="admin")
    with pytest.raises(BootstrapError, match="already exists"):
        bootstrap_admin("second@example.test", "Two", "a-very-long-password")


def test_bootstrap_refuses_short_password():
    with pytest.raises(BootstrapError, match="at least"):
        bootstrap_admin("root@example.test", "Root", "short")


def test_bootstrap_requires_explicit_promote(make_user):
    make_user(email="existing@example.test")
    with pytest.raises(BootstrapError, match="--promote-existing"):
        bootstrap_admin("existing@example.test", None, "a-very-long-password")
    user, action = bootstrap_admin("existing@example.test", None, None, promote_existing=True)
    assert action == "promoted" and user.role == "admin"


def test_bootstrapped_admin_can_log_in(client):
    bootstrap_admin("root@example.test", "Root", "a-very-long-password")
    r = client.post("/api/v1/auth/login",
                    json={"email": "root@example.test", "password": "a-very-long-password"})
    assert r.status_code == 200
    assert r.json()["user"]["role"] == "admin"
