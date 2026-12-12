# CLAUDE.md — rules for working in this repository

Lokesh Growth OS (LGO) is a local-first research, drafting and analytics tool for the X account `your_handle`. Read `docs/IMPLEMENTATION_DECISIONS.md` first; it overrides the other docs.

## Hard rules (in force until the publishing milestone is approved)

Automatic publishing through the official X API was decided on 2026-12-01 (docs/IMPLEMENTATION_DECISIONS.md §2, §6) but is **milestone 10** and needs its own approval, an X API budget and the owner's recorded consent. Until then the rules below stand. Browser automation, scraping, cookie reuse, likes, follows, unsolicited replies and DMs stay excluded permanently.

- No X credentials, cookies, session tokens or browser profiles. No x.com / twitter.com / api.x.com client code.
- No Playwright, Selenium or any browser automation dependency.
- No likes, follows, unfollows, DMs, reply sending or posting. No X write API.
- Never execute LLM output. No `eval`, `exec`, `subprocess`, `os.system` or dynamic imports in `src/`.
- Untrusted text (imports, model output, idea text) is data only. It never selects a job kind, config key, SQL fragment or file path.
- Cloud providers are disabled; the approved API budget is ₹0. Never enable one or add a key.
- Never commit secrets or anything under `data/`.
- Never read, run, import or copy the legacy `twitter-growth-agents-share` / `x-agents-update` projects.
- Do not invent analytics, metrics or personal experiences for Lokesh.

## Commands

```
uv sync --locked          # install from lockfile
uv run pytest             # all tests (live Ollama tests skip when it is down)
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run lgo --help
```

## Layout

`src/lgo/` package · `alembic/` migrations · `config/` YAML · `tests/{unit,integration,security}` · `docs/` decisions and audits · `data/` local DB (gitignored).
