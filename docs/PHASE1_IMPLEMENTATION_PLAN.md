# Phase 1 Implementation Plan

Date: 2026-12-01. Scope: the foundation only (master prompt §8). Decisions referenced as D*/E* are in IMPLEMENTATION_DECISIONS.md.

## 1. Structure

The recommended layout from the master prompt is kept, with three small changes:

| Change | Reason |
|---|---|
| `src/lgo/db/alembic/` → `alembic/` at repo root plus `alembic.ini` | Alembic's standard layout; keeps migration scripts out of the importable package. `env.py` imports `lgo.db.models` |
| Add `src/lgo/cli.py` (`lgo` command: `init-db`, `serve`, `worker --once`, `bench`) | One documented entry point for vi; avoids ad-hoc scripts |
| Add `src/lgo/static/vendor/htmx.min.js` with its SHA-256 in `docs/VENDORED.md` | HTMX vendored, no CDN (§4 of the master prompt) |
| Benchmark is the `lgo bench` command, not a loose script | Reproducible, and every call is logged to `llm_calls` |

`data/` (DB, backups, benchmark output) and `evals/` exist but `data/` is gitignored.

## 2. Task breakdown (one component per step, each with tests)

| # | Component | Main files | Tests | Done when |
|---|---|---|---|---|
| T1 | Scaffold + tooling | `pyproject.toml`, `uv.lock`, `.gitignore`, `.pre-commit-config.yaml`, `CLAUDE.md`, `README.md` | smoke import; `test_no_forbidden_deps` (lockfile has no playwright/selenium/langchain/…) | `uv sync --locked`, ruff, pyright, pytest green |
| T2 | Core: settings, IST/UTC time, ULIDs, logging with redaction, keyring wrapper | `core/config.py`, `core/time.py`, `core/ids.py`, `core/logging.py`, `core/secrets.py` | redaction of key-like strings; IST rendering; keyring mocked | |
| T3 | Database: models for the 20 tables, session with WAL + foreign keys, Alembic baseline | `db/models.py`, `db/session.py`, `alembic/versions/0001_*.py` | `alembic upgrade head` on temp DB; `PRAGMA journal_mode` = wal; constraints; model round-trip | |
| T4 | Provider core: schemas, protocol, Fake adapter, budget gate, ledger, router, timeout/retry, structured-output validation | `schemas/llm.py`, `providers/*.py`, `providers/adapters/fake.py` | every call writes one `llm_calls` row; invalid JSON rejected; retries bounded; cloud with ₹0 budget rejected **with zero transport calls**; disabled provider refused | |
| T5 | Ollama adapter | `providers/adapters/ollama.py` | `httpx.MockTransport` tests (schema `format`, timeout, connection refused → visible error); live test marked `@pytest.mark.ollama`, skipped if Ollama is down | |
| T6 | Job queue + worker + run history | `orchestrator/jobs.py`, `worker.py` | lease is exclusive; failed job retried up to `max_attempts` then `failed` with error; no double execution; `runs` rows written | |
| T7 | Demo pipeline | `orchestrator/pipelines.py`, `schemas/idea.py` | idea validated → provider → `IdeaBrief` validated → saved as `drafts`/`draft_versions` (status `demo`) → ledger row; invalid output fails the run visibly | |
| T8 | Dashboard | `api/app.py`, `api/routes/*.py`, `api/security.py`, templates | Host check (bad Host → 400); CSRF (missing/wrong token → 403); CSP header present; no external `<script src>`; autoescape on | |
| T9 | Ollama benchmark | `lgo bench` | — | results table in `docs/OLLAMA_BENCHMARK.md` |
| T10 | Security + dependency review, acceptance check, git/GitHub | `docs/PHASE1_COMPLETION_REPORT.md` | secret scan of tracked files; `pip-audit`-style check via `uvx`; all §7 boxes | private repo pushed (if vi signed in) |

## 3. Dependencies (runtime, pinned via `uv.lock`)

`fastapi`, `uvicorn` (no `[standard]` extras), `sqlalchemy>=2`, `alembic`, `pydantic>=2`, `pydantic-settings`, `httpx`, `jinja2`, `python-multipart` (form posts), `pyyaml`, `keyring`, `python-ulid`, `tzdata` (IST on Windows).

Dev: `pytest`, `ruff`, `pyright`, `pre-commit`.

Deliberately **not** added: any LLM SDK (Ollama is called over its HTTP API with httpx), any browser automation, LangChain/LangGraph/CrewAI, Redis/Celery, Postgres drivers, `tenacity` (the retry loop is ~30 lines and easier to test), a CSRF library (double-submit token implemented in ~40 lines with `secrets.compare_digest`, tested).

## 4. Security design points (from SECURITY_REVIEW §3.2)

- Uvicorn bound to `127.0.0.1` only; the CLI refuses any other host.
- Host header must be `127.0.0.1:<port>` or `localhost:<port>`.
- CSRF: per-session random token in an HttpOnly SameSite=Strict cookie, echoed in a hidden form field/HTMX header; compared in constant time on every POST.
- CSP: `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`, plus `X-Content-Type-Options`, `Referrer-Policy: no-referrer`.
- LLM output is stored and rendered escaped. No `eval`, no `subprocess`, no dynamic import anywhere in `src/` (security test greps for them).
- Untrusted text (idea text, model output) is never used as a job kind, config key or SQL fragment; job kinds are an Enum allow-list.
- Logs: secrets redacted; prompt bodies not logged; `llm_calls` stores hash + sizes.
- Security tests also assert no `x.com`/`twitter.com` hostnames and no cookie/browser-profile handling in `src/`.

## 5. Ollama benchmark method

1. Close Chrome and other heavy apps (only ~1.7 GB RAM was free at inspection).
2. Pull two models (≈8 GB total, approved): one ~3–4B and one ~7–8B at Q4. Exact tags picked from the current Ollama library at run time and recorded.
3. For each model: 10 runs of the demo `IdeaBrief` prompt with JSON-schema `format`. Record cold-load time, median/p90 latency, tokens/s (from Ollama's eval counts), VRAM via `nvidia-smi`, RAM via process stats, JSON-schema pass rate.
4. Record limitations honestly (e.g. generic phrasing, factual errors). No quality score is invented; quality is judged later on vi's labelled eval set.

## 6. Risk register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| 7–8B model does not fit in 6 GB VRAM with useful context | Medium | Slow drafting | Use 3–4B for structured tasks; cap context; document |
| Low free RAM causes swapping during inference | High while Chrome is open | Slow/unstable runs | Benchmark with Chrome closed; document requirement |
| Python 3.14 system install confuses tooling | Low | Build errors | uv-managed 3.13 pinned in `.python-version` |
| GitHub sign-in not completed | Medium | No remote | Local repo is fully usable; push later |
| Windows Defender slows uv installs | Low | Time only | None needed |
| Scope creep into writers/publishing | Medium | Phase slips, policy risk | Acceptance list is the scope; anything else goes to OPEN_QUESTIONS |
| Legacy folders with `browser_profile` on the same laptop | Existing | Account exposure | Never read by LGO; `.gitignore` blocks `browser_profile/`; vi to remove (Q14) |
| Fake provider output mistaken for real content | Low | Misleading demo | Fake output is tagged `provider=fake` in DB and UI; never a fallback |

## 7. Test strategy and acceptance mapping

- **Unit** (`tests/unit`): core utils, schemas, budget gate, router, retry policy, ledger, job leasing.
- **Integration** (`tests/integration`): temp SQLite via Alembic; full demo pipeline with Fake adapter; FastAPI `TestClient` against the dashboard; optional live Ollama test (`-m ollama`).
- **Security** (`tests/security`): forbidden deps, forbidden code patterns, Host/CSRF/CSP, no external scripts in templates, no X write surface, secrets-in-tracked-files scan.
- Commands: `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`.

Every acceptance criterion in master prompt §10 maps to at least one automated test, except: "Git repository is private" (checked with `gh repo view --json visibility`), "Ollama adapter works" (live test + benchmark), "Application installs from the lockfile" (`uv sync --locked` in a clean venv).

## 8. Order of work and checkpoints with vi

T1 → T2 → T3 → T4 → T5 → T6 → T7 → T8 → T9 → T10. Progress is reported after each component (what was built, tests run, results, open issues). The GitHub repo is created at T1 if vi has signed in by then; otherwise at T10.
