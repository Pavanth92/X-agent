# Security

## What it can and cannot do

- Dashboard binds to 127.0.0.1 only (not configurable). Host header check, CSRF token plus Origin check on every form, strict CSP, no CORS, request size limits. There is **no password**: anyone who can use your Windows session can use it.
- No X login, cookies, tokens, browser automation, scraping, posting, likes, follows, replies or DMs. No code path for them exists, and tests fail if one appears.
- Cloud AI is disabled and the budget is ₹0; requests are rejected before they are sent. Local providers must be on loopback. No API keys are stored.
- Model output is data: never executed, never used as a path, SQL, job type or setting.
- Only two modules open network connections: the research fetcher and the local Ollama client.

## Research fetcher

HTTPS only, exact host allowlist, X hosts always refused, no userinfo, ports or IP literals. Every address a name resolves to must be public (including IPv4 inside NAT64), and the connection goes to that checked address while TLS verifies the real name. At most 3 redirects, each rechecked. 2 MB cap, no compressed bodies, 15 s per step and 60 s in total, no cookies. robots.txt and crawl delay are honoured for article pages. XML is parsed with defusedxml.

## Untrusted text

Source text is wrapped in delimiters that are neutralised in any spelling, and prompts say to ignore instructions inside it. Facts, numbers and quotations are then checked without a model, and again by a separate model pass. A small local model can still be fooled or wrong, so a person approves everything.

## Files

Uploads are recognised by content (PNG, JPEG, GIF, WebP, MP4), named by hash, stored under `data\assets` and served only from there with `nosniff`. Images are not decoded on the server. SVG and everything else is refused.

## Data

`data\`, backups, logs, archives and `.env` files are ignored by Git. Logs are redacted for key-like strings. The X archive importer reads an allowlist of files and never direct messages.

## Audit, 2 December 2026

Fixed: unbounded slow responses; decompression before the size cap; NAT64 addresses; delimiter spelling; untrusted titles in the plan prompt; unlimited request bodies; manual runs that skipped the run lock and stop switch; stop switch ignored mid-run; lock and lease not renewed; `tick` hiding failures; publication records that skipped visual approval; uploads missing from backups; unbounded log; scheduled runs able to change packages. `pip-audit`: no known vulnerabilities in the locked packages on that date.

## Accepted risks

- No dashboard password (single-user laptop).
- Backups and the database are not encrypted; use Windows device encryption.
- `uv run` from a terminal may install what `uv.lock` pins.
- Uploaded media may contain metadata (flagged, not removed).

## Reporting

This is a private repository. Open an issue there; do not include secrets.
