from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from lgo.api.app import create_app
from lgo.api.security import CSRF_COOKIE
from lgo.core.config import REPO_ROOT, Settings, load_providers
from lgo.db.models import DraftVersion, Idea
from lgo.providers.adapters.fake import FakeAdapter
from lgo.runtime import Runtime, build_runtime

PORT = 8765
HOST = f"127.0.0.1:{PORT}"
TEMPLATES = REPO_ROOT / "src" / "lgo" / "api" / "templates"


@pytest.fixture
def rt(tmp_path: Path) -> Runtime:
    settings = Settings(data_dir=tmp_path, config_dir=REPO_ROOT / "config", port=PORT)
    fake = FakeAdapter()
    return build_runtime(
        settings,
        providers=load_providers(REPO_ROOT / "config" / "providers.yaml"),
        adapters={"fake": fake},
    )


@pytest.fixture
def client(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url=f"http://{HOST}")


def token(client: TestClient) -> str:
    resp = client.get("/")
    assert resp.status_code == 200
    value = client.cookies.get(CSRF_COOKIE)
    assert value
    return value


def test_dashboard_renders_with_security_headers(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert resp.headers["x-frame-options"] == "DENY"
    for label in (
        "System status",
        "Security status",
        "Job queue",
        "Recent runs",
        "API usage and budget",
    ):
        assert label in resp.text


@pytest.mark.parametrize(
    "bad_host", ["evil.example:8765", "127.0.0.1:9999", "192.168.1.5:8765", ""]
)
def test_host_validation_rejects_other_hosts(client: TestClient, bad_host: str) -> None:
    resp = client.get("/", headers={"host": bad_host})
    assert resp.status_code == 400


def test_localhost_name_is_allowed(client: TestClient) -> None:
    assert client.get("/healthz", headers={"host": f"localhost:{PORT}"}).status_code == 200


def test_post_without_csrf_is_rejected(client: TestClient) -> None:
    token(client)
    resp = client.post("/ideas", data={"text": "an idea without a token"}, follow_redirects=False)
    assert resp.status_code == 403


def test_post_with_wrong_csrf_is_rejected(client: TestClient) -> None:
    token(client)
    resp = client.post(
        "/ideas",
        data={"text": "an idea with a bad token", "csrf_token": "x" * 43},
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_cross_origin_post_is_rejected(client: TestClient) -> None:
    t = token(client)
    resp = client.post(
        "/ideas",
        data={"text": "cross origin attempt", "csrf_token": t},
        headers={"origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_same_origin_post_accepted_and_null_origin_rejected(client: TestClient) -> None:
    t = token(client)
    ok = client.post(
        "/ideas",
        data={"text": "same origin browser post", "route": "demo_fake", "csrf_token": t},
        headers={"origin": f"http://{HOST}"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    bad = client.post(
        "/ideas",
        data={"text": "opaque origin post", "route": "demo_fake", "csrf_token": t},
        headers={"origin": "null"},
        follow_redirects=False,
    )
    assert bad.status_code == 403


def test_referrer_policy_keeps_same_origin_header(client: TestClient) -> None:
    assert client.get("/").headers["referrer-policy"] == "same-origin"


def test_demo_flow_through_dashboard(client: TestClient, rt: Runtime) -> None:
    t = token(client)
    resp = client.post(
        "/ideas",
        data={
            "text": "What I learned shipping a side project",
            "route": "demo_fake",
            "csrf_token": t,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    resp = client.post("/worker/run-once", data={"csrf_token": t}, follow_redirects=False)
    assert resp.status_code == 303

    page = client.get("/").text
    assert "[fake provider output]" in page  # the result is shown
    assert "succeeded" in page  # run history
    assert "fake" in page and "₹0.00" in page  # provider usage and cost
    with rt.sf() as s:
        assert s.scalars(select(DraftVersion)).one()


def test_output_is_escaped(client: TestClient, rt: Runtime) -> None:
    t = token(client)
    client.post(
        "/ideas",
        data={"text": "<script>alert(1)</script> idea text", "route": "demo_fake", "csrf_token": t},
    )
    page = client.get("/").text
    assert "<script>alert(1)</script>" not in page
    with rt.sf() as s:
        assert s.scalars(select(Idea)).one().text.startswith("<script>")


def test_invalid_idea_is_rejected_with_message(client: TestClient) -> None:
    t = token(client)
    resp = client.post("/ideas", data={"text": "short", "csrf_token": t})
    assert resp.status_code == 422 and "Not accepted" in resp.text


def test_cloud_route_cannot_be_selected(client: TestClient) -> None:
    t = token(client)
    resp = client.post(
        "/ideas", data={"text": "try a cloud route", "route": "cloud", "csrf_token": t}
    )
    assert resp.status_code == 422


def test_no_api_docs_exposed(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_templates_load_no_external_resources() -> None:
    pattern = re.compile(r"""(src|href)\s*=\s*["'](?!/static/|/|#)""", re.IGNORECASE)
    for template in TEMPLATES.glob("*.html"):
        text = template.read_text(encoding="utf-8")
        assert not pattern.search(text), f"external resource in {template.name}"
        assert "<script>" not in text and "onclick" not in text.lower(), (
            f"inline script in {template.name}"
        )
        assert "| safe" not in text and "autoescape false" not in text


def test_static_files_have_no_external_urls() -> None:
    css = (REPO_ROOT / "src" / "lgo" / "api" / "static" / "app.css").read_text(encoding="utf-8")
    assert "http://" not in css and "https://" not in css and "@import" not in css
