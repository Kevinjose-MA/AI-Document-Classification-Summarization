"""Step 8: CORS only reflects configured origins; never wildcard; no credentials."""
from app.core.cors import parse_cors_origins

DEV = "http://localhost:5173"


def _preflight(client, origin):
    return client.options("/api/v1/documents", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    })


def test_configured_origin_is_allowed(client):
    r = _preflight(client, DEV)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == DEV
    assert "access-control-allow-credentials" not in r.headers


def test_unknown_origin_is_not_reflected(client):
    r = _preflight(client, "https://evil.example")
    assert r.headers.get("access-control-allow-origin") is None
    simple = client.get("/health", headers={"Origin": "https://evil.example"})
    assert simple.headers.get("access-control-allow-origin") is None


def test_no_wildcard_header_ever(client):
    r = client.get("/health", headers={"Origin": DEV})
    assert r.headers["access-control-allow-origin"] == DEV


def test_error_responses_keep_cors_headers(client):
    """413 from the body-size limit must still be readable by the allowed frontend."""
    r = client.post("/api/v1/documents/upload",
                    headers={"Origin": DEV, "Content-Length": str(10 ** 10)}, content=b"x")
    assert r.status_code == 413
    assert r.headers.get("access-control-allow-origin") == DEV


def test_parse_rejects_wildcards_and_malformed():
    raw = "*, https://*.vercel.app, https://app.example.com/, ftp://x.example, " \
          "https://app.example.com/path, HTTPS://Prod.Example.org"
    assert parse_cors_origins(raw) == ["https://app.example.com", "https://prod.example.org"]


def test_parse_default_is_localhost_only():
    assert parse_cors_origins(None) == [DEV]
