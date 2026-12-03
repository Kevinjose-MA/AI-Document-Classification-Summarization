"""P0.1: GET /documents/stats — accurate, access-scoped aggregate counts."""
from datetime import datetime, timedelta

import pytest

from app.api.documents import _compute_stats
from app.core.security import principal_from_user

URL = "/api/v1/documents/stats"
NOW = datetime(2026, 12, 3, 12, 0, 0)


def _doc(make_document, owner, **fields):
    """make_document fixes routing_status/sensitivity; override them after creation."""
    overrides = {k: fields.pop(k) for k in ("routing_status", "sensitivity") if k in fields}
    doc = make_document(owner, **fields)
    for k, v in overrides.items():
        setattr(doc, k, v)
    doc.save()
    return doc


@pytest.fixture
def world(make_user, make_document):
    """
    finance: 20 docs (more than one list page) owned by a plain uploader
    legal:    3 docs (one escalated, one ready)
    stranger: 1 private doc in 'general' (only the stranger + admin can see it)
    """
    uploader, _ = make_user()
    for i in range(20):
        _doc(make_document, uploader, department="finance", filename=f"f{i}.pdf",
                      routing_status="ready" if i < 12 else "review",
                      source="email" if i % 2 else "manual",
                      received_at=NOW - timedelta(days=i))
    _doc(make_document, uploader, department="legal", filename="l0.pdf", routing_status="review",
                  received_at=NOW - timedelta(days=1))
    _doc(make_document, uploader, department="legal", filename="l1.pdf", routing_status="escalated",
                  received_at=NOW - timedelta(days=2))
    _doc(make_document, uploader, department="legal", filename="l2.pdf", routing_status="ready",
                  sensitivity="high", received_at=NOW - timedelta(days=40))
    stranger, stranger_h = make_user()
    _doc(make_document, stranger, department="general", filename="private.pdf",
                  routing_status="review", received_at=NOW)

    _, admin_h = make_user(role="admin")
    _, finance_h = make_user(role="finance")
    _, legal_h = make_user(role="legal")
    _, nobody_h = make_user()
    return {"admin": admin_h, "finance": finance_h, "legal": legal_h,
            "nobody": nobody_h, "stranger": stranger_h, "uploader": uploader}


def _get(client, headers):
    r = client.get(URL, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_admin_sees_totals_across_all_documents(client, world):
    s = _get(client, world["admin"])
    assert s["total"] == 24                                   # not capped at a page size
    assert s["by_department"] == {"finance": 20, "legal": 3, "general": 1}
    assert s["by_routing_status"] == {"ready": 13, "review": 10, "escalated": 1}
    assert s["by_source"] == {"manual": 14, "email": 10}
    assert s["needs_attention_total"] == 11


def test_department_member_sees_only_their_department(client, world):
    s = _get(client, world["finance"])
    assert s["total"] == 20
    assert s["by_department"] == {"finance": 20}
    assert s["by_routing_status"] == {"ready": 12, "review": 8}
    assert all(a["department"] == "finance" for a in s["needs_attention"])

    legal = _get(client, world["legal"])
    assert legal["total"] == 3 and legal["by_department"] == {"legal": 3}
    assert legal["by_sensitivity"] == {"medium": 2, "high": 1}


def test_unrelated_user_sees_nothing(client, world):
    s = _get(client, world["nobody"])
    assert s["total"] == 0
    assert s["by_department"] == {} and s["needs_attention"] == []
    assert s["needs_attention_total"] == 0
    assert [d["count"] for d in s["daily"]] == [0] * 7


def test_owner_sees_own_private_document_only(client, world):
    s = _get(client, world["stranger"])
    assert s["total"] == 1 and s["by_department"] == {"general": 1}
    assert [a["filename"] for a in s["needs_attention"]] == ["private.pdf"]


def test_unauthenticated_is_rejected(client, world):
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_stats_route_is_not_treated_as_a_document_id(client, world):
    # Before the route existed, /documents/stats fell through to /documents/{doc_id} -> 404.
    assert "total" in _get(client, world["admin"])


def test_stats_match_the_paginated_list_total(client, world):
    for who in ("admin", "finance", "legal", "nobody", "stranger"):
        listed = client.get("/api/v1/documents?per_page=5", headers=world[who]).json()["total"]
        assert _get(client, world[who])["total"] == listed, who


def test_needs_attention_is_newest_first_capped_and_leaks_no_storage_ids(client, world):
    s = _get(client, world["admin"])
    flagged = s["needs_attention"]
    assert len(flagged) == 8
    assert {a["routing_status"] for a in flagged} <= {"review", "escalated", "failed", "rejected"}
    dates = [a["received_at"] for a in flagged]
    assert dates == sorted(dates, reverse=True)
    assert set(flagged[0]) == {"id", "filename", "routing_status", "department", "received_at"}
    assert "secret" not in str(s)                     # no public_id / file_url / summaries


def test_daily_window_and_30_day_count(world):
    from app.models.models import UserModel
    admin = UserModel.objects(role="admin").first()
    s = _compute_stats(principal_from_user(admin), now=NOW)
    assert [d["date"] for d in s["daily"]] == [(NOW - timedelta(days=6 - i)).date().isoformat()
                                               for i in range(7)]
    # finance: one doc per day for days 0..6 ; legal: day 1 and day 2 ; private: day 0
    assert [d["count"] for d in s["daily"]] == [1, 1, 1, 1, 2, 2, 2]
    # finance days 0..19 (20) + legal day 1,2 (2) + private (1); legal day 40 excluded
    assert s["last_30_days"] == 23


def test_missing_and_mixed_case_values_are_normalised(client, make_user, make_document):
    owner, h = make_user()
    _doc(make_document, owner, department="Finance", filename="a.pdf", routing_status="Review",
                  sensitivity=None)
    s = _get(client, h)
    assert s["by_routing_status"] == {"review": 1}
    assert s["by_sensitivity"] == {"unknown": 1}
    assert s["by_department"] == {"finance": 1}
