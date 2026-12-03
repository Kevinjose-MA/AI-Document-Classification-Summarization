"""Step 6: SSRF protection for user-supplied URLs (ingest-link, HackRx fetcher)."""
import socket

import pytest

import app.core.net_safety as ns
from app.models.ingestion_source import IngestionSourceModel

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


# ── Fakes ─────────────────────────────────────────────────────────────────────
class FakeDNS:
    """host -> list of answers; each call pops the next answer set if a list of lists."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def __call__(self, host, port, *a, **k):
        self.calls.append(host)
        answers = self.table[host]
        if answers and isinstance(answers[0], list):  # sequence of answers (rebinding)
            answers = answers.pop(0)
        out = []
        for ip in answers:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            out.append((fam, socket.SOCK_STREAM, 6, "", (ip, port)))
        return out


class FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self._headers = headers or {}
        self._body = body

    def getheaders(self):
        return list(self._headers.items())

    def read(self, n):
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk


class FakeWeb:
    """Records (host, pinned_ip, path) for each connection; serves scripted responses."""

    def __init__(self, routes):
        self.routes = routes  # (host, path) -> FakeResp
        self.connections = []

    def __call__(self, host, ip, port, timeout):
        web = self

        class Conn:
            def request(self, method, path, headers=None):
                web.connections.append((host, ip, path))
                self._key = (host, path)

            def getresponse(self):
                return web.routes[self._key]

            def close(self):
                pass

        return Conn()


@pytest.fixture
def net(monkeypatch):
    def install(dns_table, routes=None):
        dns = FakeDNS(dns_table)
        web = FakeWeb(routes or {})
        monkeypatch.setattr(socket, "getaddrinfo", dns)
        monkeypatch.setattr(ns, "_open_connection", web)
        return dns, web
    return install


# ── Static URL policy ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("url", [
    "http://example.com/a.pdf",                 # plaintext
    "ftp://example.com/a.pdf",
    "file:///etc/passwd",
    "C:/secrets/report.pdf",                    # local path (LFI in legacy code)
    "/etc/passwd",
    "gopher://example.com/",
    "https://user:pw@example.com/a.pdf",        # credentials
    "https://example.com@169.254.169.254/",     # userinfo confusion
    "https://example.com:8443/a.pdf",           # non-443 port
    "https://example.com:22/",
    "https:///nohost",
    "https://example.com/a.pdf\r\nX-Injected: 1",
    "https://example.com/" + "a" * 3000,
])
def test_static_policy_rejects(url):
    with pytest.raises(ns.UnsafeURLError):
        ns.validate_url(url)


def test_static_policy_accepts_plain_https():
    assert ns.validate_url("https://files.example.com/docs/a.pdf?x=1") == \
        ("files.example.com", 443, "/docs/a.pdf?x=1")


def test_host_allowlist(monkeypatch):
    monkeypatch.setenv("INGEST_LINK_ALLOWED_HOSTS", ".sharepoint.com,files.example.org")
    ns.validate_url("https://kmrl.sharepoint.com/a.pdf")
    ns.validate_url("https://files.example.org/a.pdf")
    for bad in ("https://evil.com/a.pdf", "https://sharepoint.com.evil.com/a.pdf",
                "https://xfiles.example.org/a.pdf"):
        with pytest.raises(ns.UnsafeURLError):
            ns.validate_url(bad)


# ── Address classification (IPv4 + IPv6 + embedded IPv4) ──────────────────────
@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254",
    "100.64.0.1", "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255",
    "198.18.0.1", "192.0.0.1", "192.0.2.1",
    "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:169.254.169.254",       # IPv4-mapped
    "2002:7f00:1::1", "2002:a9fe:a9fe::1",              # 6to4 of 127.0.0.1 / metadata
    "64:ff9b::a00:1", "64:ff9b::a9fe:a9fe",             # NAT64 of 10.0.0.1 / metadata
    "2001:0:4136:e378:8000:63bf:3fff:fdd2",              # Teredo
    "2001:db8::1",                                       # documentation
])
def test_non_public_addresses_blocked(net, ip):
    net({"target.example": [ip]})
    with pytest.raises(ns.UnsafeURLError):
        ns.resolve_public_ip("target.example", 443)


@pytest.mark.parametrize("ip", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_public_addresses_allowed(net, ip):
    net({"target.example": [ip]})
    assert ns.resolve_public_ip("target.example", 443) == ip


def test_mixed_public_and_private_answers_rejected(net):
    net({"target.example": ["93.184.216.34", "10.0.0.7"]})
    with pytest.raises(ns.UnsafeURLError):
        ns.resolve_public_ip("target.example", 443)


@pytest.mark.parametrize("url", ["https://127.0.0.1/a.pdf", "https://[::1]/a.pdf",
                                 "https://169.254.169.254/latest/meta-data/",
                                 "https://[::ffff:10.0.0.1]/a.pdf"])
def test_literal_ip_urls_blocked_without_dns(net, url):
    dns, _ = net({})
    with pytest.raises(ns.UnsafeURLError):
        ns.safe_fetch(url, max_bytes=10_000)
    assert dns.calls == []


def test_numeric_hostname_forms_go_through_address_check(net):
    # e.g. https://2130706433/ — the resolver turns it into 127.0.0.1, which is then blocked.
    net({"2130706433": ["127.0.0.1"]})
    with pytest.raises(ns.UnsafeURLError):
        ns.safe_fetch("https://2130706433/", max_bytes=10_000)


# ── DNS rebinding ─────────────────────────────────────────────────────────────
def test_connection_is_pinned_to_the_validated_ip(net):
    """
    Rebinding DNS: first answer public, every later answer private. The fetcher must
    resolve exactly once and connect to that validated IP; the HTTP layer must never
    re-resolve (FakeWeb receives the pinned IP, not a hostname to look up).
    """
    dns, web = net(
        {"rebind.example": [["93.184.216.34"], ["127.0.0.1"], ["127.0.0.1"]]},
        {("rebind.example", "/a.pdf"): FakeResp(200, {"content-type": "application/pdf"}, PDF)},
    )
    res = ns.safe_fetch("https://rebind.example/a.pdf", max_bytes=10_000)
    assert res.content == PDF
    assert dns.calls == ["rebind.example"]                 # one resolution
    assert web.connections == [("rebind.example", "93.184.216.34", "/a.pdf")]


def test_pinned_connection_uses_ip_for_tcp_and_hostname_for_tls(monkeypatch):
    seen = {}

    def fake_create_connection(address, timeout=None, *a, **k):
        seen["address"] = address

        class S:
            def close(self):
                pass
        return S()

    class Ctx:
        # attributes http.client inspects on a real SSLContext
        verify_mode = __import__("ssl").CERT_REQUIRED
        check_hostname = True
        post_handshake_auth = None

        def wrap_socket(self, sock, server_hostname=None):
            seen["sni"] = server_hostname
            return sock

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    conn = ns._PinnedHTTPSConnection("files.example.com", "93.184.216.34", 443, 5, Ctx())
    conn.connect()
    assert seen["address"] == ("93.184.216.34", 443)
    assert seen["sni"] == "files.example.com"


# ── Redirects ─────────────────────────────────────────────────────────────────
def test_redirect_to_private_address_blocked(net):
    net({"public.example": ["93.184.216.34"], "internal.example": ["10.0.0.5"]},
        {("public.example", "/a.pdf"): FakeResp(302, {"location": "https://internal.example/x"})})
    with pytest.raises(ns.UnsafeURLError):
        ns.safe_fetch("https://public.example/a.pdf", max_bytes=10_000)


@pytest.mark.parametrize("location", ["http://public.example/a.pdf",
                                      "https://169.254.169.254/latest/meta-data/",
                                      "https://[::1]/", "file:///etc/passwd"])
def test_redirect_to_unsafe_scheme_or_literal_blocked(net, location):
    net({"public.example": ["93.184.216.34"]},
        {("public.example", "/a.pdf"): FakeResp(301, {"location": location})})
    with pytest.raises(ns.UnsafeURLError):
        ns.safe_fetch("https://public.example/a.pdf", max_bytes=10_000)


def test_safe_redirect_is_followed_and_revalidated(net):
    dns, web = net(
        {"a.example": ["93.184.216.34"], "b.example": ["93.184.216.35"]},
        {("a.example", "/x"): FakeResp(307, {"location": "https://b.example/doc.pdf"}),
         ("b.example", "/doc.pdf"): FakeResp(200, {}, PDF)})
    res = ns.safe_fetch("https://a.example/x", max_bytes=10_000)
    assert res.url == "https://b.example/doc.pdf" and res.content == PDF
    assert dns.calls == ["a.example", "b.example"]


def test_redirect_loop_capped(net):
    net({"a.example": ["93.184.216.34"]},
        {("a.example", "/x"): FakeResp(302, {"location": "/x"})})
    with pytest.raises(ns.FetchError, match="redirects"):
        ns.safe_fetch("https://a.example/x", max_bytes=10_000)


# ── Size caps ─────────────────────────────────────────────────────────────────
def test_declared_oversize_rejected(net):
    net({"a.example": ["93.184.216.34"]},
        {("a.example", "/big"): FakeResp(200, {"content-length": "999999"}, b"x")})
    with pytest.raises(ns.FetchError, match="too large"):
        ns.safe_fetch("https://a.example/big", max_bytes=1000)


def test_streamed_oversize_rejected_without_content_length(net):
    net({"a.example": ["93.184.216.34"]},
        {("a.example", "/big"): FakeResp(200, {}, b"x" * 500_000)})
    with pytest.raises(ns.FetchError, match="too large"):
        ns.safe_fetch("https://a.example/big", max_bytes=1000)


# ── Through the API ───────────────────────────────────────────────────────────
@pytest.fixture
def link_source(make_user):
    user, h = make_user(role="finance")
    src = IngestionSourceModel(type="cloud_link", label="links", department="finance",
                               created_by=str(user.id), is_manual=True).save()
    return src, h


@pytest.mark.parametrize("url", ["http://169.254.169.254/latest/meta-data/",
                                 "https://169.254.169.254/latest/meta-data/",
                                 "https://127.0.0.1/admin", "file:///etc/passwd",
                                 "https://[::ffff:10.0.0.1]/"])
def test_ingest_link_rejects_internal_targets(client, net, link_source, url):
    net({})
    src, h = link_source
    r = client.post(f"/api/v1/ingestion-sources/{src.id}/ingest-link", headers=h, data={"url": url})
    assert r.status_code == 400


def test_ingest_link_rejects_hostname_resolving_private(client, net, link_source):
    net({"intranet.example": ["192.168.0.10"]})
    src, h = link_source
    r = client.post(f"/api/v1/ingestion-sources/{src.id}/ingest-link", headers=h,
                    data={"url": "https://intranet.example/a.pdf"})
    assert r.status_code == 400


def test_ingest_link_works_for_public_pdf(client, net, link_source):
    """Previously always failed with NameError(content_type) -> 500."""
    net({"files.example": ["93.184.216.34"]},
        {("files.example", "/q3/report.pdf"): FakeResp(200, {"content-type": "text/html"}, PDF)})
    src, h = link_source
    r = client.post(f"/api/v1/ingestion-sources/{src.id}/ingest-link", headers=h,
                    data={"url": "https://files.example/q3/report.pdf"})
    assert r.status_code == 200, r.text
    from app.models.models import DocumentModel
    doc = DocumentModel.objects(id=r.json()["document"]["document_id"]).first()
    assert doc.filename == "report.pdf" and doc.content_type == "application/pdf"


def test_ingest_link_rejects_non_document_content(client, net, link_source):
    net({"files.example": ["93.184.216.34"]},
        {("files.example", "/page"): FakeResp(200, {"content-type": "text/html"}, b"<html></html>")})
    src, h = link_source
    r = client.post(f"/api/v1/ingestion-sources/{src.id}/ingest-link", headers=h,
                    data={"url": "https://files.example/page"})
    assert r.status_code == 415


def test_ingest_link_requires_department_access(client, net, link_source, make_user):
    net({})
    src, _ = link_source
    _, legal_h = make_user(role="legal")
    r = client.post(f"/api/v1/ingestion-sources/{src.id}/ingest-link", headers=legal_h,
                    data={"url": "https://files.example/a.pdf"})
    assert r.status_code == 403
