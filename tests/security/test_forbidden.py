"""Guards for the Phase 1 hard restrictions (IMPLEMENTATION_DECISIONS §2).

These scan the lockfile and source tree, so they fail as soon as a forbidden
dependency or code pattern is introduced.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "lgo"

FORBIDDEN_PACKAGES = {
    # browser automation
    "playwright",
    "selenium",
    "undetected-chromedriver",
    "pyppeteer",
    "splinter",
    "mechanize",
    # X/Twitter clients
    "tweepy",
    "twikit",
    "twscrape",
    "python-twitter",
    "twitter",
    "ntscraper",
    "snscrape",
    # excluded frameworks / infra (D16)
    "langchain",
    "langchain-core",
    "langgraph",
    "crewai",
    "redis",
    "celery",
    "psycopg",
    "psycopg2",
    "psycopg2-binary",
    "asyncpg",
}


def _locked_package_names() -> set[str]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    return {pkg["name"].lower() for pkg in lock.get("package", [])}


def test_lockfile_has_no_forbidden_packages() -> None:
    found = _locked_package_names() & FORBIDDEN_PACKAGES
    assert not found, f"forbidden packages in uv.lock: {sorted(found)}"


def _source_files() -> list[Path]:
    return [p for p in SRC.rglob("*.py") if p.is_file()]


FORBIDDEN_CODE = {
    "eval(": re.compile(r"(?<![\w.])eval\s*\("),
    "exec(": re.compile(r"(?<![\w.])exec\s*\("),
    "subprocess": re.compile(r"\bsubprocess\b"),
    "os.system": re.compile(r"\bos\.(system|popen|exec\w*|spawn\w*)\b"),
    "dynamic import": re.compile(r"\b(__import__|importlib\.import_module)\b"),
    "pickle": re.compile(r"\bpickle\b"),
}


def test_no_code_execution_primitives_in_src() -> None:
    hits: list[str] = []
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        for label, pattern in FORBIDDEN_CODE.items():
            if pattern.search(text):
                hits.append(f"{path.relative_to(ROOT)}: {label}")
    assert not hits, "forbidden code primitives:\n" + "\n".join(hits)


X_HOSTS = re.compile(r"\b(x\.com|twitter\.com|twimg\.com|t\.co/)", re.IGNORECASE)
X_AUTH_WORDS = re.compile(r"\b(auth_token|ct0|browser_profile|user_data_dir)\b")


def test_no_x_endpoints_or_session_handling_in_src() -> None:
    hits: list[str] = []
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        if path == X_DENYLIST_FILE:
            # strip the one allowed line, then scan the rest normally
            text = "\n".join(
                line for line in text.splitlines() if not line.startswith("DENYLIST_SUFFIXES =")
            )
        patterns = [X_AUTH_WORDS]
        if path not in X_HOSTNAME_ALLOWED:
            patterns.append(X_HOSTS)
        for pattern in patterns:
            for m in pattern.finditer(text):
                hits.append(f"{path.relative_to(ROOT)}: {m.group(0)}")
    assert not hits, "X client / session code found:\n" + "\n".join(hits)


# Files that may *mention* X hostnames (e.g. to recognise status URLs inside the owner's
# own archive) but must never make network requests.
X_HOSTNAME_ALLOWED = {
    SRC / "importers" / "x_archive.py",
    SRC / "experiments" / "metrics.py",  # validates a post URL the owner types in
}
# The research fetcher names X hosts only in its denylist constant (to refuse them).
X_DENYLIST_FILE = SRC / "research" / "fetch.py"
NETWORK_MODULES = re.compile(
    r"^\s*(import|from)\s+(httpx|requests|urllib|http\.client|socket|aiohttp)\b", re.M
)


def test_x_hostname_files_have_no_network_access() -> None:
    for path in X_HOSTNAME_ALLOWED:
        text = path.read_text(encoding="utf-8")
        assert not NETWORK_MODULES.search(text), f"{path.name} must not import network modules"


def test_gitignore_excludes_sensitive_paths() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for required in ("data/", ".env", "browser_profile/", "*.db", "backups/"):
        assert required in gitignore, f".gitignore must exclude {required}"
