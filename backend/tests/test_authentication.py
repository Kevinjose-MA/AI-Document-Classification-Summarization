"""Step 1: single DB-backed authentication dependency."""
from datetime import datetime, timedelta

import jwt

from app.core.config import SECRET_KEY


def _token(payload):
    return {"Authorization": "Bearer " + jwt.encode(payload, SECRET_KEY, algorithm="HS256")}


def test_missing_token_is_401(client):
    assert client.get("/api/v1/documents").status_code == 401


def test_garbage_token_is_401(client):
    r = client.get("/api/v1/documents", headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401


def test_token_signed_with_other_key_is_401(client, make_user):
    user, _ = make_user()
    forged = jwt.encode({"user_id": str(user.id), "role": "admin",
                         "exp": datetime.utcnow() + timedelta(hours=1)},
                        "supersecret123", algorithm="HS256")
    r = client.get("/api/v1/documents", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


def test_expired_token_is_401(client, make_user):
    user, _ = make_user()
    headers = _token({"user_id": str(user.id), "exp": datetime.utcnow() - timedelta(minutes=1)})
    assert client.get("/api/v1/documents", headers=headers).status_code == 401


def test_token_for_deleted_user_is_401(client, make_user):
    user, headers = make_user()
    user.delete()
    assert client.get("/api/v1/documents", headers=headers).status_code == 401


def test_deactivated_user_is_rejected_immediately(client, make_user):
    user, headers = make_user()
    assert client.get("/api/v1/documents", headers=headers).status_code == 200
    user.is_active = False
    user.save()
    assert client.get("/api/v1/documents", headers=headers).status_code == 401


def test_role_claim_in_token_is_ignored(client, make_user):
    """A token claiming admin for a plain user must not grant admin."""
    user, _ = make_user(role="user")
    headers = _token({"user_id": str(user.id), "role": "admin",
                      "exp": datetime.utcnow() + timedelta(hours=1)})
    assert client.get("/api/v1/auth/users", headers=headers).status_code == 403


def test_demotion_takes_effect_without_new_token(client, make_user):
    admin, headers = make_user(role="admin")
    assert client.get("/api/v1/auth/users", headers=headers).status_code == 200
    admin.role = "user"
    admin.save()
    assert client.get("/api/v1/auth/users", headers=headers).status_code == 403


def test_login_rejects_deactivated_account(client, make_user):
    user, _ = make_user(is_active=False, email="off@example.test")
    r = client.post("/api/v1/auth/login",
                    json={"email": "off@example.test", "password": "correct-horse-battery"})
    assert r.status_code == 403


def test_login_succeeds_for_active_account(client, make_user):
    make_user(email="on@example.test")
    r = client.post("/api/v1/auth/login",
                    json={"email": "on@example.test", "password": "correct-horse-battery"})
    assert r.status_code == 200 and r.json()["token"]
