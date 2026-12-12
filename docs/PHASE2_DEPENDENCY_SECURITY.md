# Phase 2 Dependency and Security Impact Assessment

Status: **PROPOSAL.** Date: 2026-12-01. Baseline: Phase 1 (56 locked packages, `pip-audit` clean, no outbound network except loopback Ollama).

## 1. Dependencies

| Package | Need | Recommendation | Risk notes |
|---|---|---|---|
| `defusedxml` | Parse RSS/Atom (feeds, arXiv API) safely | **Add** | Small, pure Python, purpose-built to block XXE/billion-laughs. Pin via lockfile |
| `feedparser` | Full-featured feed parser | **Do not add** | Larger surface; we only need title/link/date/summary from RSS 2.0 and Atom, which ~150 lines on `defusedxml.ElementTree` covers with tests |
| HTML article extractor (`trafilatura`, `readability-lxml`, `selectolax`) | Turn arbitrary web pages into text | **Defer** (decision P2-D8) | `trafilatura` pulls many deps (lxml etc.). Phase 2 can work from feed summaries, API JSON, and text vi pastes. If needed later, prefer `selectolax` (single C-extension) behind the same fetch client |
| `urllib.robotparser`, `ipaddress`, `socket`, `difflib`, `sqlite3` FTS5 | robots.txt, SSRF checks, similarity, retrieval | **Stdlib, no new deps** | FTS5 availability checked at startup |
| Embeddings (`sqlite-vec`, an Ollama embedding model) | Semantic retrieval/dedup | **Defer** | Adds a native extension and a model download; FTS5 + n-gram overlap first, decide with eval data |
| Scheduler library (APScheduler etc.) | Cron triggers | **Do not add** | `lgo tick` + `schedules` table is enough; no long-running process |
| `hypothesis` (dev) | Property tests for parsers and offset integrity | **Add (dev only)** | Test-time only |
| Cloud SDKs (anthropic, google-genai, openai) | — | **Do not add** | Budget ₹0; gate stays |

Net change: **+1 runtime dependency (`defusedxml`), +1 dev dependency (`hypothesis`)**, both subject to `pip-audit` and the forbidden-package test. The existing ban list (Playwright, Selenium, X clients, LangChain, etc.) is unchanged.

## 2. Security impact

Phase 2 adds three new risk areas: **outbound network**, **untrusted content at scale**, and **unattended execution**.

### 2.1 Outbound network (Research Agent)

| Threat | Control | Test |
|---|---|---|
| SSRF to localhost/LAN (e.g. Ollama admin API, router UI) | Resolve DNS first; refuse loopback, private, link-local, multicast, reserved ranges (IPv4 and IPv6); connect to the vetted IP | Mock resolver returning 127.0.0.1 / 10.x / ::1 / 169.254.169.254 → refused before connect |
| Open redirect to a non-allowlisted host | Follow redirects manually (max 3); re-check host and IP each hop | Redirect chain tests |
| Huge/slow responses, decompression bombs | 2 MB streamed cap after decompression; 15 s total timeout; content-type allowlist | Oversize and slow-drip fixtures |
| XML attacks (XXE, entity expansion) | `defusedxml` only | Malicious XML fixtures |
| Fetching x.com / twitter.com | Hard-coded denylist in addition to the allowlist; security test scans config and code | Config validation test |
| Being impolite or violating source terms | robots.txt honoured; per-source minimum interval; identifying but **generic** User-Agent (no personal data); conditional GET (ETag/Last-Modified) | Unit tests for interval enforcement |
| Leaking personal data in requests | Requests carry no cookies, no auth, no query built from user data; URLs come only from `sources` | Code scan + test |

Source terms to verify at implementation time (not assumed): Hacker News Firebase API, arXiv API rate guidance, GitHub REST unauthenticated rate limit, each RSS publisher's terms.

### 2.2 Untrusted content (prompt injection, fabricated claims)

| Threat | Control | Test |
|---|---|---|
| Instructions inside fetched/pasted text | Wrapped as data with neutralised delimiters (Phase 1 pattern); agents have no tools; outputs are schema-validated data; job kinds, schedules, budgets and config cannot be written by any pipeline step | Injection corpus D6 (40 cases), assertions on DB/config state after each case |
| Model "citing" text that is not in the source | Quotes verified verbatim against stored text; ids must exist | Hallucinated-quote fixtures |
| Fabricated first-person claims | Brand Guardian deterministic + fact-match stage; fail blocks approval | Fabricated-claim corpus D5 |
| Stored XSS via fetched content | Jinja2 autoescape (Phase 1), no `| safe`, strict CSP | Existing template tests + fetched-HTML fixture rendered in dashboard |
| Copyright exposure | Store snippets and capped normalised text locally; drafts checked for overlap with sources (M7) | Originality tests |

### 2.3 Unattended execution (scheduler)

| Threat | Control |
|---|---|
| A runaway schedule fills the queue or the disk | Per-schedule daily caps; min interval 30 min; DB size check in `lgo tick`; global `automation_enabled` switch in a config file |
| A schedule is created or changed by model output | Schedules editable only via the dashboard (CSRF-protected, audited) or config; no pipeline step can write `schedules` |
| Persistence at OS level (Windows Task Scheduler) | Only if vi approves (P2-D3); a single task that runs `lgo tick` as vi's user, no elevation, documented removal command |
| Work running while vi is away produces unreviewed public content | Impossible by design: nothing leaves the machine; drafts stop at `in_review` |
| Duplicate work after a crash | Idempotency keys, step checkpoints, unique constraints (schema proposal) |

### 2.4 Unchanged guarantees

No X credentials, cookies or browser profiles; no browser automation; no posting; dashboard on 127.0.0.1 with Host/CSRF/CSP; secrets only in the OS keyring (Phase 2 needs none); every model call in the ledger; cloud calls rejected before transmission at ₹0.

## 3. Privacy

- Profile facts and own posts never leave the laptop (local model only; cloud is disabled anyway).
- `public_ok = false` facts are excluded from generation prompts.
- Fetch requests do not contain any of vi's or Lokesh's data.
