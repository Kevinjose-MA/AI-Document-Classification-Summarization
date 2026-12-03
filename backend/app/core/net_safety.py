"""
SSRF-safe outbound fetching for user-supplied URLs.

Design
------
* HTTPS only, port 443 only, no URL credentials, bounded URL length.
* Optional host allowlist via INGEST_LINK_ALLOWED_HOSTS (comma-separated; a
  leading dot allows subdomains, e.g. ".sharepoint.com").
* The hostname is resolved ONCE per hop. Every resolved address (IPv4 and IPv6)
  must be publicly routable; if any is not, the request is refused. Checks cover
  private, loopback, link-local (incl. 169.254.169.254 cloud metadata), CGNAT,
  multicast, reserved, unspecified, documentation/benchmark ranges, and IPv6
  forms that embed IPv4 (IPv4-mapped, 6to4, Teredo, NAT64 64:ff9b::/96).
* DNS-rebinding defence: the TCP connection is opened to the exact IP that was
  validated (connection pinning). The hostname is used only for TLS SNI and
  certificate verification, so the HTTP layer never performs a second lookup
  that an attacker-controlled DNS server could answer differently.
* Redirects are followed manually (max 3) and every hop is re-validated from scratch.
* Response size is capped while streaming; connect/read timeouts and an overall
  deadline bound the time spent.
"""
import http.client
import ipaddress
import os
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlsplit

MAX_URL_LENGTH = 2048
MAX_REDIRECTS = 3
ALLOWED_PORTS = {443}
DEFAULT_TIMEOUT = 15.0
DEFAULT_DEADLINE = 45.0

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_EXTRA_BLOCKED = [ipaddress.ip_network(n) for n in (
    "100.64.0.0/10",    # CGNAT (is_private is False for this range on some Pythons)
    "192.0.0.0/24",     # IETF protocol assignments
    "198.18.0.0/15",    # benchmarking
    "0.0.0.0/8",
)]


class UnsafeURLError(ValueError):
    """The URL or one of its resolved addresses is not allowed."""


class FetchError(RuntimeError):
    """The fetch failed for a non-policy reason (HTTP error, timeout, too large)."""


@dataclass
class FetchResult:
    url: str
    status: int
    headers: dict = field(default_factory=dict)
    content: bytes = b""

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


def _ip_is_public(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _ip_is_public(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return _ip_is_public(ip.sixtofour)
        if ip.teredo is not None:
            server, client = ip.teredo
            return _ip_is_public(server) and _ip_is_public(client)
        if ip in _NAT64:
            return _ip_is_public(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if any(ip in net for net in _EXTRA_BLOCKED if net.version == ip.version):
        return False
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.is_unspecified):
        return False
    return ip.is_global


def _allowed_hosts() -> list:
    raw = os.getenv("INGEST_LINK_ALLOWED_HOSTS", "")
    return [h.strip().lower() for h in raw.split(",") if h.strip()]


def _host_allowed(host: str) -> bool:
    allow = _allowed_hosts()
    if not allow:
        return True
    for entry in allow:
        if entry.startswith("."):
            if host == entry[1:] or host.endswith(entry):
                return True
        elif host == entry:
            return True
    return False


def validate_url(url: str):
    """Static checks. Returns (hostname, port, path_with_query)."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise UnsafeURLError("URL missing or too long")
    if any(c in url for c in "\r\n\t\x00 "):
        raise UnsafeURLError("URL contains illegal characters")
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise UnsafeURLError("Only https:// URLs are allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UnsafeURLError("Credentials in URLs are not allowed")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeURLError("URL has no host")
    try:
        port = parts.port or 443
    except ValueError:
        raise UnsafeURLError("Invalid port")
    if port not in ALLOWED_PORTS:
        raise UnsafeURLError("Only port 443 is allowed")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None and not _ip_is_public(literal):
        raise UnsafeURLError("Address is not publicly routable")
    if not _host_allowed(host):
        raise UnsafeURLError("Host is not on the allowed list")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return host, port, path


def resolve_public_ip(host: str, port: int) -> str:
    """Resolve once; every address must be public. Returns the address to pin."""
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None  # not an IP literal -> resolve below
    if literal is not None:
        # Checked outside the try: UnsafeURLError subclasses ValueError and must not be swallowed.
        if not _ip_is_public(literal):
            raise UnsafeURLError("Address is not publicly routable")
        return str(literal)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchError(f"DNS resolution failed: {e}")
    addresses = []
    for info in infos:
        addr = info[4][0].split("%")[0]  # strip IPv6 zone id
        ip = ipaddress.ip_address(addr)
        if not _ip_is_public(ip):
            # Refuse outright: mixed answers are a classic rebinding/pivot trick.
            raise UnsafeURLError("Host resolves to a non-public address")
        addresses.append(str(ip))
    if not addresses:
        raise FetchError("Host did not resolve")
    return addresses[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection to a pre-validated IP; SNI + cert checks use the hostname."""

    def __init__(self, host, pinned_ip, port, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def _open_connection(host, ip, port, timeout):
    """Seam for tests: returns an object with request()/getresponse()/close()."""
    ctx = ssl.create_default_context()
    return _PinnedHTTPSConnection(host, ip, port, timeout, ctx)


def safe_fetch(url: str, max_bytes: int, timeout: float = DEFAULT_TIMEOUT,
               deadline: float = DEFAULT_DEADLINE, max_redirects: int = MAX_REDIRECTS,
               accept: Optional[str] = None) -> FetchResult:
    started = time.monotonic()
    current = url
    for hop in range(max_redirects + 1):
        host, port, path = validate_url(current)
        ip = resolve_public_ip(host, port)
        conn = _open_connection(host, ip, port, timeout)
        try:
            headers = {"Host": host, "User-Agent": "DocumentIngest/1.0",
                       "Accept-Encoding": "identity"}
            if accept:
                headers["Accept"] = accept
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}

            if status in (301, 302, 303, 307, 308):
                location = resp_headers.get("location")
                if not location:
                    raise FetchError("Redirect without Location")
                current = urljoin(current, location)
                continue  # next hop is validated from scratch

            if status >= 400:
                raise FetchError(f"Remote server returned HTTP {status}")

            declared = resp_headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise FetchError("Remote file is too large")

            chunks, total = [], 0
            while True:
                if time.monotonic() - started > deadline:
                    raise FetchError("Download took too long")
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise FetchError("Remote file is too large")
                chunks.append(chunk)
            return FetchResult(url=current, status=status, headers=resp_headers,
                               content=b"".join(chunks))
        except (socket.timeout, TimeoutError):
            raise FetchError("Connection timed out")
        except ssl.SSLError as e:
            raise FetchError(f"TLS error: {e.__class__.__name__}")
        except OSError as e:
            if isinstance(e, (UnsafeURLError, FetchError)):
                raise
            raise FetchError(f"Connection failed: {e.__class__.__name__}")
        finally:
            conn.close()
    raise FetchError("Too many redirects")
