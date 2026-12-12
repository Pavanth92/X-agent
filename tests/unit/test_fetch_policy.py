from __future__ import annotations

import httpx
import pytest

from lgo.research.fetch import (
    MAX_BYTES,
    FetchFailedError,
    FetchRefusedError,
    SafeFetcher,
    check_url,
    resolve_public,
)

ALLOWED = frozenset({"export.arxiv.org", "github.blog"})
PUBLIC_IP = "93.184.216.34"


def public(_host: str) -> list[str]:
    return [PUBLIC_IP]


@pytest.mark.parametrize(
    ("url", "msg"),
    [
        ("http://export.arxiv.org/api", "only https"),
        ("https://user:pw@export.arxiv.org/api", "userinfo"),
        ("https://export.arxiv.org@evil.example/api", "userinfo"),
        ("https://export.arxiv.org:8443/api", "ports"),
        ("https://93.184.216.34/api", "IP-literal"),
        ("https://[::1]/api", "IP-literal"),
        ("https://x.com/home", "denylist"),
        ("https://api.twitter.com/2/tweets", "denylist"),
        ("https://evil.example/", "allowlist"),
        ("https://arxiv.org.evil.example/", "allowlist"),
    ],
)
def test_url_policy(url: str, msg: str) -> None:
    with pytest.raises(FetchRefusedError, match=msg):
        check_url(url, ALLOWED | {"x.com", "api.twitter.com"})


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "::1",
        "fd00::1",
        "100.64.0.1",
        "0.0.0.0",
    ],
)
def test_non_public_resolution_refused(addr: str) -> None:
    with pytest.raises(FetchRefusedError, match="non-public"):
        resolve_public("export.arxiv.org", lambda _h: [PUBLIC_IP, addr])


def test_connection_is_pinned_to_validated_ip_with_hostname_sni() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, content=b"<feed/>", headers={"content-type": "application/atom+xml"}
        )

    fetcher = SafeFetcher(ALLOWED, resolver=public, transport=httpx.MockTransport(handler))
    result = fetcher.get("https://export.arxiv.org/api/query?x=1")
    req = seen[0]
    assert req.url.host == PUBLIC_IP and req.url.query == b"x=1"
    assert req.headers["host"] == "export.arxiv.org"
    assert req.extensions["sni_hostname"] == "export.arxiv.org"
    assert "cookie" not in req.headers and "authorization" not in req.headers
    assert result.resolved_ip == PUBLIC_IP and result.body == b"<feed/>"


def test_private_dns_refused_before_any_connection() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    fetcher = SafeFetcher(
        ALLOWED, resolver=lambda _h: ["127.0.0.1"], transport=httpx.MockTransport(handler)
    )
    with pytest.raises(FetchRefusedError):
        fetcher.get("https://github.blog/changelog/feed/")
    assert calls == 0


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example/",
        "http://github.blog/x",
        "https://127.0.0.1/",
        "https://user@github.blog/",
    ],
)
def test_redirects_are_revalidated(location: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": location})

    fetcher = SafeFetcher(ALLOWED, resolver=public, transport=httpx.MockTransport(handler))
    with pytest.raises(FetchRefusedError):
        fetcher.get("https://github.blog/changelog/feed/")


def test_redirect_to_rebinding_host_is_refused() -> None:
    hops = iter(["93.184.216.34", "10.1.2.3"])  # second resolution turns private

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://github.blog/next"})

    fetcher = SafeFetcher(
        ALLOWED, resolver=lambda _h: [next(hops)], transport=httpx.MockTransport(handler)
    )
    with pytest.raises(FetchRefusedError, match="non-public"):
        fetcher.get("https://github.blog/changelog/feed/")


def test_too_many_redirects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "https://github.blog/loop"})

    fetcher = SafeFetcher(ALLOWED, resolver=public, transport=httpx.MockTransport(handler))
    with pytest.raises(FetchRefusedError, match="too many redirects"):
        fetcher.get("https://github.blog/changelog/feed/")


def test_size_cap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (MAX_BYTES + 10))

    fetcher = SafeFetcher(ALLOWED, resolver=public, transport=httpx.MockTransport(handler))
    with pytest.raises(FetchFailedError, match="2 MB"):
        fetcher.get("https://github.blog/changelog/feed/")


def test_http_errors_and_timeouts_are_visible() -> None:
    def err(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(FetchFailedError, match="503"):
        SafeFetcher(ALLOWED, resolver=public, transport=httpx.MockTransport(err)).get(
            "https://github.blog/a"
        )
    with pytest.raises(FetchFailedError, match="timeout"):
        SafeFetcher(ALLOWED, resolver=public, transport=httpx.MockTransport(slow)).get(
            "https://github.blog/a"
        )


def test_stop_switch_blocks_everything() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    fetcher = SafeFetcher(
        ALLOWED, resolver=public, transport=httpx.MockTransport(handler), enabled=lambda: False
    )
    with pytest.raises(FetchRefusedError, match="stop switch"):
        fetcher.get("https://github.blog/changelog/feed/")
    assert calls == 0
