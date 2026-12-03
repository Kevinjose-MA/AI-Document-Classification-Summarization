"""Step 7: the legacy LLM endpoint is off by default, admin-only, and SSRF/LFI-guarded."""
import pytest

import app.main as main_mod

BODY = {"documents": ["https://files.example/policy.pdf"], "questions": ["What is covered?"]}
URL = "/api/v1/hackrx/run"


def test_disabled_by_default_returns_404_even_unauthenticated(client):
    assert client.post(URL, json=BODY).status_code == 404


def test_disabled_returns_404_for_admin_too(client, make_user):
    _, admin_h = make_user(role="admin")
    assert client.post(URL, json=BODY, headers=admin_h).status_code == 404


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_HACKRX_ENDPOINT", "true")


def test_enabled_requires_authentication(client, enabled):
    assert client.post(URL, json=BODY).status_code == 401


@pytest.mark.parametrize("role", ["user", "finance", "legal"])
def test_enabled_requires_admin(client, enabled, make_user, role):
    _, h = make_user(role=role)
    assert client.post(URL, json=BODY, headers=h).status_code == 403


@pytest.mark.parametrize("doc", [
    "http://169.254.169.254/latest/meta-data/",
    "https://127.0.0.1/x.pdf",
    "file:///etc/passwd",
    "C:/Users/admin/.env.pdf",          # local path would have been open()ed by extract_clauses
    "/app/backend/.env",
    "https://[::1]/a.pdf",
])
def test_enabled_rejects_unsafe_document_urls(client, enabled, make_user, doc):
    _, admin_h = make_user(role="admin")
    r = client.post(URL, json={"documents": [doc], "questions": ["q"]}, headers=admin_h)
    assert r.status_code == 400


def test_enabled_caps_number_of_urls(client, enabled, make_user):
    _, admin_h = make_user(role="admin")
    many = {"documents": [f"https://f{i}.example/a.pdf" for i in range(11)], "questions": ["q"]}
    assert client.post(URL, json=many, headers=admin_h).status_code == 400


def test_legacy_fetches_use_safe_fetcher(monkeypatch):
    calls = []

    def fake_safe_fetch(url, max_bytes, timeout=10, **kw):
        calls.append(url)
        raise main_mod.UnsafeURLError("blocked")

    monkeypatch.setattr(main_mod, "safe_fetch", fake_safe_fetch)
    with pytest.raises(main_mod.UnsafeURLError):
        main_mod._safe_get("https://hackrx.in/x?u=http://169.254.169.254/", timeout=3)
    assert calls == ["https://hackrx.in/x?u=http://169.254.169.254/"]
    assert not hasattr(main_mod, "requests") or "requests.get" not in open(main_mod.__file__, encoding="utf-8").read()


def test_embedded_url_in_answer_text_goes_through_safe_fetcher(monkeypatch):
    """
    handle_dynamic_get_requests allowlists by substring ('hackrx.in' in url), which
    'http://169.254.169.254/?hackrx.in' satisfies. The fetch must now be routed
    through safe_fetch, and the real policy must refuse it.
    """
    import app.core.net_safety as ns
    routed = []

    def spy(url, **kw):
        routed.append(url)
        return ns.safe_fetch(url, **kw)   # real policy, no network needed to refuse

    monkeypatch.setattr(main_mod, "safe_fetch", spy)
    out = main_mod.handle_dynamic_get_requests(
        "see http://169.254.169.254/latest/?hackrx.in for details")
    assert routed == ["http://169.254.169.254/latest/?hackrx.in"]
    with pytest.raises(ns.UnsafeURLError):
        ns.safe_fetch("http://169.254.169.254/latest/?hackrx.in", max_bytes=10)
    assert out == "see http://169.254.169.254/latest/?hackrx.in for details"  # unchanged, nothing fetched
