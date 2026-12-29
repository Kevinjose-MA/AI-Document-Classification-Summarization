"""Accounts created by an admin must replace their temporary password before using the API."""
from app.models.models import OrganizationModel


def _added_user(client, make_user):
    org = OrganizationModel(name="Acme").save()
    _, admin_h = make_user(role="admin", org_id=str(org.id))
    r = client.post("/api/v1/auth/users", headers=admin_h, json={
        "name": "New Person", "email": "new@example.test", "password": "temporary-pass", "role": "user"})
    assert r.status_code == 201, r.text
    login = client.post("/api/v1/auth/login", json={"email": "new@example.test", "password": "temporary-pass"})
    assert login.json()["user"]["must_change_password"] is True
    return {"Authorization": f"Bearer {login.json()['token']}"}


def test_temporary_password_only_unlocks_change_password(client, make_user):
    h = _added_user(client, make_user)
    r = client.get("/api/v1/documents", headers=h)
    assert r.status_code == 403 and r.json()["detail"] == "password_change_required"
    assert client.get("/api/v1/org", headers=h).status_code == 403


def test_changing_password_unlocks_the_account(client, make_user):
    h = _added_user(client, make_user)
    r = client.post("/api/v1/auth/change-password", headers=h,
                    json={"current_password": "temporary-pass", "new_password": "my-own-secret"})
    assert r.status_code == 200, r.text
    assert client.get("/api/v1/documents", headers=h).status_code == 200
    assert client.post("/api/v1/auth/login", json={"email": "new@example.test", "password": "temporary-pass"}).status_code == 401
    login = client.post("/api/v1/auth/login", json={"email": "new@example.test", "password": "my-own-secret"})
    assert login.json()["user"]["must_change_password"] is False


def test_change_password_rejects_wrong_current_reuse_and_short(client, make_user):
    h = _added_user(client, make_user)
    url = "/api/v1/auth/change-password"
    assert client.post(url, headers=h, json={"current_password": "wrong", "new_password": "my-own-secret"}).status_code == 400
    assert client.post(url, headers=h, json={"current_password": "temporary-pass", "new_password": "temporary-pass"}).status_code == 400
    assert client.post(url, headers=h, json={"current_password": "temporary-pass", "new_password": "short"}).status_code == 422
    assert client.post(url, json={"current_password": "temporary-pass", "new_password": "my-own-secret"}).status_code == 401


def test_self_registered_and_existing_users_are_not_forced(client, make_user):
    _, h = make_user()
    assert client.get("/api/v1/documents", headers=h).status_code == 200
    r = client.post("/api/v1/auth/register", json={"name": "Owner", "email": "owner@example.test",
                                                   "password": "owner-password", "organization": "Owner Co"})
    assert r.status_code in (200, 201), r.text
    assert client.post("/api/v1/auth/login", json={"email": "owner@example.test", "password": "owner-password"}
                       ).json()["user"]["must_change_password"] is False
