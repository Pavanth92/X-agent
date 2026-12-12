"""Safe outbound HTTP for research. The only module in LGO that talks to the internet.

Every request:
- must be https, without userinfo, on the default port, to a host on the allowlist
  (derived from config/sources.yaml) and not on the hard X denylist;
- is resolved first; every resolved address must be a global (public) IP, and the
  connection is then made to that exact IP (DNS-rebinding protection) while TLS
  still verifies the certificate for the original hostname (SNI + Host header);
- follows at most 3 redirects, re-checking every hop with the same rules;
- is GET only, no cookies, no auth, generic User-Agent, 15 s timeout, 2 MB cap.
"""

from __future__ import annotations

import ipaddress
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

USER_AGENT = "lgo-research/0.1 (personal research tool; local)"
DENYLIST_SUFFIXES = ("x.com", "twitter.com", "t.co", "twimg.com")
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 15.0
MAX_REDIRECTS = 3
DEADLINE_S = 60.0  # whole request including redirects and body

NAT64 = ipaddress.ip_network("64:ff9b::/96")

Resolver = Callable[[str], list[str]]


class FetchRefusedError(Exception):
    """The request was refused before any connection (policy), or a hop violated policy."""


class FetchDisabledError(FetchRefusedError):
    """The stop switch is on: nothing was tried, so it says nothing about the source."""


class FetchFailedError(Exception):
    """The request was allowed but failed (network, status, size, timeout)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        transient: bool = False,
        final_url: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient  # worth one more try in the same run
        self.final_url = final_url


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    status_code: int
    content_type: str
    body: bytes
    resolved_ip: str
    etag: str | None = None
    last_modified: str | None = None
    truncated: bool = False


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _denied(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in DENYLIST_SUFFIXES)


def check_url(url: str, allowed_hosts: frozenset[str]) -> str:
    """Validate a URL against the policy. Returns the lower-cased hostname."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise FetchRefusedError("only https URLs are allowed")
    if parts.username or parts.password or "@" in parts.netloc:
        raise FetchRefusedError("URLs with userinfo are not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise FetchRefusedError("URL has no host")
    if parts.port not in (None, 443):
        raise FetchRefusedError("non-default ports are not allowed")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise FetchRefusedError("IP-literal hosts are not allowed")
    if _denied(host):
        raise FetchRefusedError(f"{host} is on the X denylist")
    if host not in allowed_hosts:
        raise FetchRefusedError(f"{host} is not on the source allowlist")
    return host


def resolve_public(host: str, resolver: Resolver) -> str:
    try:
        addresses = resolver(host)
    except OSError as exc:
        raise FetchFailedError(f"DNS lookup failed for {host}", transient=True) from exc
    if not addresses:
        raise FetchFailedError(f"DNS returned no addresses for {host}")
    for addr in addresses:
        ip = ipaddress.ip_address(addr)
        # NAT64 (64:ff9b::/96) carries an IPv4 address in its last 32 bits: check that one too.
        inner = (
            ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            if isinstance(ip, ipaddress.IPv6Address) and ip in NAT64
            else ip
        )
        if not ip.is_global or ip.is_multicast or not inner.is_global or inner.is_multicast:
            raise FetchRefusedError(f"{host} resolves to a non-public address ({addr})")
    return addresses[0]


def _pinned_url(url: str, ip: str) -> str:
    parts = urlsplit(url)
    netloc = f"[{ip}]" if ":" in ip else ip
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


class SafeFetcher:
    def __init__(
        self,
        allowed_hosts: frozenset[str],
        *,
        resolver: Resolver = system_resolver,
        transport: httpx.BaseTransport | None = None,
        enabled: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._allowed = frozenset(h.lower() for h in allowed_hosts)
        self._resolver = resolver
        self._transport = transport
        self._enabled = enabled

    def get(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        truncate: bool = False,
    ) -> FetchResult:
        """truncate=True keeps the first MAX_BYTES of an oversized body instead of failing.
        Never more than MAX_BYTES is kept either way."""
        if not self._enabled():
            raise FetchDisabledError("automation stop switch is on (config/automation.yaml)")
        original = url
        deadline = self._clock() + DEADLINE_S
        with httpx.Client(
            timeout=httpx.Timeout(TIMEOUT_S, connect=5.0),
            transport=self._transport,
            follow_redirects=False,
            trust_env=False,  # ignore proxy environment variables
        ) as client:
            for _hop in range(MAX_REDIRECTS + 1):
                host = check_url(url, self._allowed)
                ip = resolve_public(host, self._resolver)
                # identity: a compressed body could expand past the cap before it is counted
                headers = {
                    "Host": host,
                    "User-Agent": USER_AGENT,
                    "Accept": "*/*",
                    "Accept-Encoding": "identity",
                }
                if etag:
                    headers["If-None-Match"] = etag
                if last_modified:
                    headers["If-Modified-Since"] = last_modified
                request = client.build_request(
                    "GET", _pinned_url(url, ip), headers=headers, extensions={"sni_hostname": host}
                )
                try:
                    response = client.send(request, stream=True)
                except httpx.TimeoutException as exc:
                    raise FetchFailedError(
                        f"timeout fetching {host}", transient=True, final_url=url
                    ) from exc
                except httpx.RequestError as exc:
                    raise FetchFailedError(
                        f"network error fetching {host}", transient=True, final_url=url
                    ) from exc
                try:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise FetchFailedError("redirect without Location")
                        url = urljoin(url, location)
                        continue
                    if response.status_code >= 400:
                        raise FetchFailedError(
                            f"{host} returned HTTP {response.status_code}",
                            status_code=response.status_code,
                            transient=response.status_code in (500, 502, 504),
                            final_url=url,
                        )
                    encoding = response.headers.get("content-encoding", "identity").lower()
                    if encoding not in ("", "identity"):
                        raise FetchFailedError(
                            f"{host} sent a compressed response ({encoding[:20]})", final_url=url
                        )
                    body, truncated = _read_capped(
                        response, truncate, lambda: self._clock() > deadline
                    )
                except httpx.RequestError as exc:  # the connection broke while reading the body
                    raise FetchFailedError(
                        f"network error reading from {host}", transient=True, final_url=url
                    ) from exc
                finally:
                    response.close()
                if response.status_code == 304:
                    return FetchResult(original, url, 304, "", b"", ip, etag, last_modified)
                return FetchResult(
                    url=original,
                    final_url=url,
                    status_code=response.status_code,
                    content_type=response.headers.get("content-type", ""),
                    body=body,
                    resolved_ip=ip,
                    etag=response.headers.get("etag"),
                    last_modified=response.headers.get("last-modified"),
                    truncated=truncated,
                )
        raise FetchRefusedError("too many redirects")


def _read_capped(
    response: httpx.Response, truncate: bool, expired: Callable[[], bool]
) -> tuple[bytes, bool]:
    declared = response.headers.get("content-length")
    if not truncate and declared and declared.isdigit() and int(declared) > MAX_BYTES:
        raise FetchFailedError("response larger than the 2 MB limit")
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        if expired():
            raise FetchFailedError("the response took too long", transient=True)
        total += len(chunk)
        if total > MAX_BYTES:
            if truncate:
                return (b"".join(chunks) + chunk)[:MAX_BYTES], True
            raise FetchFailedError("response larger than the 2 MB limit")
        chunks.append(chunk)
    return b"".join(chunks), False
