# Lokesh Growth OS: Architecture

Status: design proposal, 2026-12-01. Nothing here is implemented yet.

> **Reconciled 2026-12-01 for Phase 1.** IMPLEMENTATION_DECISIONS.md overrides this document where they differ. Key changes:
> - Additional API budget is **₹0**: cloud providers are disabled by default and Phase 1 builds only the Fake and Ollama adapters (§6.3 below is the *future* shape, not the Phase 1 config).
> - Hardware is verified: RTX 3050 6GB Laptop GPU, 15.7 GB RAM, i7-13700HX (see §10).
> - Principle 1 ("draft, never publish") is the **Phase 1 restriction**, not a permanent decision. The long-term X automation decision is **unresolved** (X_INTEGRATION_DECISION.md). The "Publisher helper" in §2.2 is FUTURE and needs its own approval.
> - Phase 1 creates only the 20 tables listed in §4.1; the rest of §4 is FUTURE.

## 0. Design principles

1. **Draft, never publish.** The system's last automated step is putting an approved draft in a "ready to post" queue. A person posts it on X by hand. There is no X credential, cookie, browser profile or X write API anywhere in the system.
2. **Read X only through what vi gives it.** Competitor and own-account data come from manual imports (pasted posts, X data archive, analytics CSV export). No scraping of x.com.
3. **Agents are functions over a shared store.** Each agent reads typed records from SQLite, writes typed records back, and has no side-effect tools. Coordination happens through the database, not through log files or process control.
4. **Every LLM output is schema-validated** (Pydantic) and every call is metered in a ledger with a budget gate.
5. **Local-first.** Runs on one machine, one SQLite file, Ollama for local inference, cloud models only where configured and budgeted.
6. **Untrusted text stays data.** Anything from the web, imports or competitor posts is tagged untrusted and never reaches an agent that can change configuration.

---

## 1. System context

```mermaid
flowchart TB
  vi(["vi / Lokesh<br/>(human operator)"])
  subgraph LGO["Lokesh Growth OS (single machine)"]
    UI["Web dashboard<br/>FastAPI + Jinja2 + HTMX<br/>127.0.0.1 only"]
    ORCH["Orchestrator<br/>pipelines + job worker"]
    AG["12 agents"]
    PL["Provider layer<br/>routing · budgets · ledger"]
    DB[("SQLite (WAL)<br/>+ FTS5 + optional sqlite-vec")]
    UI --> ORCH --> AG --> PL
    AG <--> DB
    UI <--> DB
  end
  OLL["Ollama (local)"]
  CLOUD["Anthropic · Gemini ·<br/>OpenAI-compatible APIs"]
  SRC["Public sources<br/>RSS · Hacker News API · GitHub · arXiv"]
  X(("x.com"))
  PL --> OLL & CLOUD
  AG -->|HTTP GET, allowlisted| SRC
  vi <--> UI
  vi -->|"manual post (copy / web intent)"| X
  vi -->|"manual export: archive, analytics CSV, pasted posts"| UI
```

The only arrow into x.com is vi's own hand.

---

## 2. Components

### 2.1 Agents

Every agent implements the same contract:

```python
class Agent(Protocol):
    name: str
    task_class: TaskClass  # used by the provider router
    input_model: type[BaseModel]
    output_model: type[BaseModel]

    def run(self, ctx: RunContext, inp: BaseModel) -> BaseModel: ...
```

`RunContext` gives read access to memory (`ctx.memory`), the provider client (`ctx.llm`), the clock, the run id and the remaining budget. Agents never call each other directly; the orchestrator chains them.

| # | Agent | Responsibility | Reads | Writes | Default task class |
|---|---|---|---|---|---|
| 1 | Intelligence Agent | Normalise every incoming item (import, RSS, note) into `source_items`: language, topics, entities, summary, safety flags, untrusted marker | raw imports, feeds | `source_items`, `entities` | `extract` (cheap/local) |
| 2 | Competitor Research Agent | Analyse imported posts of reference accounts: format, hook type, topic, length, humour device; maintain per-account pattern stats | `source_items` where kind=competitor_post | `pattern_observations`, `competitor_profiles` | `analyse` |
| 3 | Trend Discovery Agent | Score candidate topics from public tech sources; apply SAFE/SKIP gate; never posts | `source_items` (feeds) | `trends` | `classify` |
| 4 | Content Idea Agent | Turn strategy + trends + pillars + memory into idea briefs (angle, pillar, format, why-now, evidence needed) | `strategy_plans`, `trends`, `pillars`, `memory_notes`, `publications` | `ideas` | `ideate` |
| 5 | Humour Writer | Draft N humour candidates for an idea in Lokesh's voice | `ideas`, `voice_profile`, examples | `drafts` (+versions) | `write` |
| 6 | Technology Writer | Draft explainers, takes, honest questions, build-in-public notes; must attach claims it relies on | `ideas`, `source_items` (evidence) | `drafts`, `claims` | `write` |
| 7 | Puzzle Generator | Generate puzzle + answer; deterministic check where possible; blind LLM solve otherwise; reject ambiguous | `ideas` | `drafts`, `puzzle_checks` | `reason` |
| 8 | Editor Agent | Score candidates against a rubric (clarity, specificity, voice fit, hook strength, length), rewrite the best, keep diff | `drafts` | `reviews`, `draft_versions` | `judge` |
| 9 | Fact Checker | Extract atomic claims, check each against attached evidence or mark unverifiable; deterministic number-preservation check | `drafts`, `claims`, `source_items` | `claim_checks` | `judge` |
| 10 | Brand Guardian | Enforce voice and policy rules: banned topics, engagement-bait phrases, politics, tone, duplicate/near-duplicate vs own history, originality vs competitor corpus | `drafts`, `brand_rules`, `publications`, competitor corpus | `reviews` | `classify` + deterministic |
| 11 | Analytics Agent | Ingest manual analytics exports; join to publications; compute per-pillar/format/hour performance with sample sizes | `metric_imports`, `publications` | `metrics`, `insights` | `analyse` (mostly SQL) |
| 12 | Strategy Agent | Weekly plan: pillar mix, experiments, what to stop; always cites insight rows and sample sizes | `insights`, `competitor_profiles`, `memory_notes` | `strategy_plans`, `experiments` | `plan` (strongest model) |

### 2.2 Platform services

| Service | Responsibility |
|---|---|
| Orchestrator | Defines pipelines as ordered steps; enqueues jobs; retries failed steps; records `runs` |
| Job worker | Single process polling the `jobs` table (SQLite `BEGIN IMMEDIATE` lease); concurrency 1–2 to stay inside local hardware and API limits |
| Scheduler | Cron-like triggers stored in `schedules` (e.g. feed refresh every 6 h, weekly strategy Monday 09:00 IST). No posting schedules exist |
| Memory service | Structured memory (tables), episodic notes (`memory_notes`), full-text search (FTS5), optional vector search (sqlite-vec with an Ollama embedding model) |
| Provider layer | See §5 and the AI provider section below |
| Policy engine | Deterministic rules (regex, lists, length, duplicate checks) run before and after LLM checks |
| Dashboard | Review queue, idea board, draft editor with diffs, approval, "ready to post" queue, analytics import, budget view |
| Publisher helper | Not a publisher. Copies text to clipboard and opens X's web compose intent (`https://x.com/intent/post?text=…`, URL to be verified at build time) in vi's own browser, where vi presses Post. Then vi pastes the post URL back to log it |

---

## 3. Content pipeline and data flow

```mermaid
sequenceDiagram
  autonumber
  participant S as Scheduler
  participant I as Intelligence
  participant T as Trend Discovery
  participant St as Strategy
  participant Id as Content Idea
  participant W as Writer (Humour/Tech/Puzzle)
  participant E as Editor
  participant F as Fact Checker
  participant B as Brand Guardian
  participant H as vi (dashboard)
  participant X as x.com (manual)

  S->>I: refresh feeds / process imports
  I->>T: new source_items
  T-->>Id: trends (SAFE only)
  St-->>Id: weekly plan (pillar mix, experiments)
  Id->>W: idea brief
  W->>E: N candidates
  E->>F: best 1–3, rewritten
  F->>B: claims checked
  B->>H: draft + scores + flags
  H->>H: edit / approve / reject (reason captured)
  H->>X: copy + open compose, post by hand
  H->>I: paste post URL → publication logged
  Note over H,St: Analytics CSV import → Analytics Agent → insights → next week's Strategy
```

Rules enforced by the orchestrator:
- A draft can reach `ready_to_post` only from `approved`, and only a human action sets `approved`.
- Any `fail` from Fact Checker or Brand Guardian blocks approval until vi overrides it with a written reason (stored).
- Ideas with "needs evidence" cannot be drafted by the Technology Writer until a source item is attached.

### 3.1 Draft lifecycle

```mermaid
stateDiagram-v2
  [*] --> idea
  idea --> drafting
  drafting --> candidates
  candidates --> edited: Editor picks + rewrites
  edited --> checked: Fact + Brand checks
  checked --> needs_changes: any fail
  needs_changes --> edited: rewrite / human edit
  checked --> in_review: all pass or warn
  in_review --> approved: human
  in_review --> rejected: human (reason)
  approved --> ready_to_post
  ready_to_post --> published: human pastes post URL
  ready_to_post --> expired: time-sensitive and stale
  published --> measured: metrics imported
  rejected --> [*]
  measured --> [*]
```

---

## 4. Shared memory and database design

SQLite in WAL mode, one file (`data/lgo.db`), migrations with Alembic. IDs are ULIDs (sortable). Timestamps are UTC ISO-8601; display in IST.

```mermaid
erDiagram
  ACCOUNTS ||--o{ SOURCE_ITEMS : "authored (competitor/own)"
  SOURCES ||--o{ SOURCE_ITEMS : produces
  SOURCE_ITEMS ||--o{ ENTITIES_LINK : mentions
  SOURCE_ITEMS ||--o{ PATTERN_OBSERVATIONS : analysed_into
  SOURCE_ITEMS ||--o{ TRENDS : supports
  STRATEGY_PLANS ||--o{ EXPERIMENTS : defines
  STRATEGY_PLANS ||--o{ IDEAS : guides
  TRENDS ||--o{ IDEAS : inspires
  IDEAS ||--o{ DRAFTS : produces
  DRAFTS ||--o{ DRAFT_VERSIONS : has
  DRAFT_VERSIONS ||--o{ CLAIMS : contains
  CLAIMS ||--o{ CLAIM_CHECKS : verified_by
  CLAIM_CHECKS }o--o{ SOURCE_ITEMS : cites
  DRAFT_VERSIONS ||--o{ REVIEWS : scored_by
  DRAFTS ||--o| APPROVALS : decided_by
  DRAFTS ||--o| PUBLICATIONS : posted_as
  PUBLICATIONS ||--o{ METRICS : measured_by
  METRIC_IMPORTS ||--o{ METRICS : loads
  EXPERIMENTS ||--o{ PUBLICATIONS : tagged
  RUNS ||--o{ LLM_CALLS : made
  JOBS ||--o| RUNS : executes
```

| Table | Key columns | Notes |
|---|---|---|
| `accounts` | id, handle, role (`own`/`reference`/`watch`), notes | `your_handle` = own, `your_handle` = reference |
| `sources` | id, kind (`rss`,`hn`,`github`,`arxiv`,`manual_import`,`x_archive`), url, enabled, trust | Allowlisted outbound hosts derive from here |
| `source_items` | id, source_id, account_id?, external_id, url, text, lang, published_at, fetched_at, untrusted bool, content_hash | Unique (source_id, external_id); FTS5 mirror `source_items_fts` |
| `entities`, `entities_link` | name, type; item_id, entity_id | People, products, companies, tech terms |
| `pattern_observations` | item_id, format, hook_type, humour_device, topic, length, has_question, has_media | Competitor Research output |
| `competitor_profiles` | account_id, period, stats_json, sample_size | Aggregates; always with n |
| `trends` | id, topic, score, safety (`safe`/`skip`), evidence_ids, first_seen, expires_at | |
| `pillars` | id, name, description, target_share | Content pillars (CONTENT_STRATEGY.md) |
| `voice_profile` | version, rules_json, examples_json, banned_phrases | Versioned; Brand Guardian reads current |
| `brand_rules` | id, kind (`regex`,`list`,`llm_rubric`), pattern, severity, rationale | |
| `strategy_plans` | id, week_start, pillar_mix_json, notes, created_by_run | |
| `experiments` | id, plan_id, hypothesis, variable, arms_json, min_n, status | |
| `ideas` | id, plan_id?, trend_id?, pillar_id, format, angle, why_now, needs_evidence bool, status | |
| `drafts` | id, idea_id, writer, status, created_at | Lifecycle above |
| `draft_versions` | id, draft_id, seq, text, author (`agent:<name>`/`human`), parent_id, char_count | Human edits stored as versions; edit distance computed |
| `claims` | id, version_id, text, kind (`number`,`fact`,`news`,`opinion`) | |
| `claim_checks` | claim_id, verdict (`supported`,`unsupported`,`unverifiable`,`contradicted`), evidence_ids, method | |
| `puzzle_checks` | version_id, stated_answer, deterministic_answer?, solver_answer, verdict | |
| `reviews` | version_id, reviewer, scores_json, verdict (`pass`,`warn`,`fail`), reasons | |
| `approvals` | draft_id, decision, reason, decided_at | Human only |
| `publications` | id, draft_id, final_text, post_url, posted_at, experiment_id? | Final text = what vi actually posted |
| `metric_imports` | id, file_name, file_hash, imported_at, row_count | |
| `metrics` | publication_id, captured_at, impressions, engagements, likes, replies, reposts, bookmarks, profile_visits, follows, raw_json | Only fields present in vi's export |
| `insights` | id, scope, statement, metric, effect, n, period, confidence | Written by Analytics Agent; must cite n |
| `memory_notes` | id, kind (`decision`,`lesson`,`preference`), text, source_ref, created_at, expires_at? | Long-term memory surfaced into prompts |
| `embeddings` | ref_table, ref_id, model, vector | Optional (sqlite-vec) |
| `jobs` | id, kind, payload_json, status, attempts, lease_until, run_after | Worker queue |
| `runs` | id, pipeline, step, agent, status, started_at, finished_at, error | |
| `llm_calls` | id, run_id, provider, model, task_class, input_tokens, output_tokens, cached_tokens, cost_usd, latency_ms, status, error_kind, schema_ok | Usage and cost ledger |
| `budgets` | provider, period (`day`,`month`), limit_usd, limit_requests | |
| `audit_log` | ts, actor, action, target, detail | Every human decision and config change |

### 4.1 Phase 1 schema subset (CONFIRMED)

Phase 1 creates exactly: `accounts`, `sources`, `source_items`, `ideas`, `drafts`, `draft_versions`, `claims`, `claim_checks`, `reviews`, `approvals`, `publications`, `llm_calls`, `budgets`, `jobs`, `runs`, `audit_log`, `memory_notes`, `voice_profile`, `brand_rules`, `pillars`. No FTS5, no embeddings. `llm_calls` stores a prompt hash and byte sizes instead of prompt text; cost is stored as integer minor units with a currency so budgets can be in ₹. Other tables arrive in later Alembic migrations.

**Memory surfaced to agents** is assembled by the Memory service per call: current voice profile, top-k similar past publications with their metrics, recent rejections with reasons, active experiments, and relevant `memory_notes`. That is how the agents "share" knowledge instead of each keeping its own JSON file.

---

## 5. API boundaries

### 5.1 Internal HTTP API (FastAPI, `127.0.0.1`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ideas?status=` | List ideas |
| POST | `/api/ideas/{id}/draft` | Enqueue drafting pipeline for an idea |
| GET | `/api/drafts/{id}` | Draft with versions, reviews, claims |
| POST | `/api/drafts/{id}/versions` | Save a human edit |
| POST | `/api/drafts/{id}/recheck` | Re-run Editor/Fact/Brand on the latest version |
| POST | `/api/drafts/{id}/decision` | `approve` / `reject` with reason (human session + CSRF token required) |
| POST | `/api/drafts/{id}/published` | Record post URL and final text |
| POST | `/api/imports/posts` | Upload pasted posts / X archive JSON for an account |
| POST | `/api/imports/metrics` | Upload analytics CSV |
| GET | `/api/insights`, `/api/strategy/current` | Read analysis |
| GET | `/api/usage?period=` | Ledger and budget status |
| POST | `/api/jobs/{kind}` | Manually trigger feed refresh, weekly strategy, etc. |

No endpoint can post to X, change budgets without a human session, or run shell commands.

### 5.2 Agent boundary
Agents receive and return Pydantic models only. They cannot open network connections except through two injected clients: `ctx.llm` (provider layer) and `ctx.fetch` (HTTP GET restricted to `sources` allowlist, size and timeout limits, robots.txt respected).

### 5.3 Provider boundary
`ctx.llm.generate(LLMRequest) -> LLMResult` (see §6). Agents name a `task_class` and an output schema, never a provider or model.

---

## 6. AI provider architecture

```mermaid
flowchart LR
  A["Agent<br/>task_class + schema"] --> R["Router<br/>policy per task_class"]
  R --> BG{"Budget gate<br/>(estimate cost)"}
  BG -- over budget --> NX["next candidate<br/>or local"]
  BG -- ok --> CB{"Circuit breaker<br/>provider healthy?"}
  CB -- open --> NX
  CB -- closed --> AD["Adapter<br/>Anthropic / Gemini / OpenAI-compat / Ollama"]
  AD --> RT["Retry: timeouts, 429, 5xx<br/>honour retry-after, jitter"]
  RT --> V{"Pydantic validate"}
  V -- invalid --> RP["one repair attempt<br/>then next candidate"]
  V -- valid --> L[("llm_calls ledger")]
  NX --> AD
  L --> A
```

### 6.1 Interfaces

```python
class LLMRequest(BaseModel):
    task_class: TaskClass  # extract | classify | ideate | write | judge | reason | analyse | plan
    system: str
    messages: list[Message]
    output_schema: type[BaseModel] | None
    max_output_tokens: int
    effort: Literal["low", "medium", "high"] | None = None  # mapped per provider
    sampling: Sampling | None = None  # dropped where unsupported
    timeout_s: float = 60
    privacy: Literal["local_only", "cloud_ok"] = "cloud_ok"


class LLMResult(BaseModel):
    provider: str
    model: str
    parsed: BaseModel | None
    text: str
    usage: Usage
    cost_usd: Decimal
    latency_ms: int
    attempts: int
    fell_back_from: list[str]


class ProviderAdapter(Protocol):
    name: str
    capabilities: Capabilities  # json_schema, sampling_params, effort, max_context, vision

    def generate(self, req: LLMRequest, model: ModelSpec) -> RawResult: ...
    def estimate_tokens(self, req: LLMRequest, model: ModelSpec) -> int: ...
```

### 6.2 Adapters

| Adapter | SDK | Structured output | Notes |
|---|---|---|---|
| Anthropic | official `anthropic` Python SDK | `output_config.format` JSON schema (or `messages.parse`) | Current API version rejects `temperature`/`top_p`/`top_k`: the adapter drops sampling and maps `effort` to `output_config.effort`. Check `stop_reason` (`refusal`, `max_tokens`) before parsing. SDK retries default to 2; set `max_retries` explicitly so retry policy lives in one place |
| Gemini | official `google-genai` SDK | response JSON schema | Model IDs and free-tier quotas change often; store them in config, verify at setup |
| OpenAI-compatible | official `openai` SDK with `base_url` | `response_format` JSON schema where the endpoint supports it; otherwise JSON mode + validation | Covers Groq, Cerebras, OpenRouter, Together, LM Studio, vLLM. Capability flags per endpoint, because "compatible" endpoints differ |
| Ollama | HTTP API (`/api/chat`) via `httpx` or `ollama` package | `format` = JSON schema | Local fallback and default for cheap tasks; model choice depends on hardware (OPEN_QUESTIONS) |

### 6.3 Routing policy (config, not code)

**Phase 1 config (CONFIRMED, budget ₹0):**

```yaml
providers:
  fake:   { enabled: true }            # tests and offline demo only; labelled as fake in every output
  ollama: { enabled: true, base_url: "http://127.0.0.1:11434", timeout_s: 120 }
  gemini:    { enabled: false, kind: cloud }
  groq:      { enabled: false, kind: cloud }
  anthropic: { enabled: false, kind: cloud }
budgets:
  cloud_total: { month_inr: 0 }        # any cloud call is rejected before transmission
routes:
  default: [ollama:benchmark_winner]   # set after the Phase 1 benchmark
```

The Fake provider is never a fallback for real work: if Ollama is down, the job fails visibly.

**Future shape** (illustrative, only once a non-zero budget is approved):

```yaml
# config/providers.yaml (illustrative; model IDs verified at setup)
providers:
  ollama:    { base_url: "http://127.0.0.1:11434", timeout_s: 120 }
  anthropic: { api_key_ref: "keyring:lgo/anthropic", timeout_s: 90 }
  gemini:    { api_key_ref: "keyring:lgo/gemini",    timeout_s: 60 }
  groq:      { kind: openai_compat, base_url: "https://api.groq.com/openai/v1", api_key_ref: "keyring:lgo/groq" }
budgets:
  anthropic: { month_usd: 15, day_usd: 1.5 }
  gemini:    { month_usd: 5 }
  groq:      { day_requests: 500 }
routes:
  extract:  [ollama:small, gemini:flash]
  classify: [ollama:small, gemini:flash]
  ideate:   [ollama:medium, anthropic:sonnet]
  write:    [anthropic:sonnet, gemini:pro, ollama:medium]
  judge:    [anthropic:sonnet, ollama:medium]
  reason:   [anthropic:opus, gemini:pro, ollama:medium]
  analyse:  [ollama:medium, anthropic:sonnet]
  plan:     [anthropic:opus, gemini:pro]
models:
  anthropic:opus:   { id: "claude-opus-5-5",   price_in: 4.00, price_out: 20.00, as_of: "2026-11-03" }
  anthropic:sonnet: { id: "claude-sonnet-5-5", price_in: 2.00, price_out: 10.00, as_of: "2026-11-03" }
  anthropic:haiku:  { id: "claude-haiku-5-5",  price_in: 0.10, price_out: 0.50,  as_of: "2026-11-03" }
  gemini:flash:     { id: "<set at setup>", price_in: null, price_out: null }
  ollama:small:     { id: "<depends on hardware>", price_in: 0, price_out: 0 }
```

Prices are USD per million tokens. Anthropic prices are from Anthropic's published rates as of 2026-11-03; every other price is left null until vi confirms the plan in use. A `null` price makes the budget gate treat the provider as "requests-limited only" and warns in the dashboard.

### 6.4 Behaviour

- **Budget gate before every call:** estimated input tokens × price + `max_output_tokens` × price must fit the remaining day and month budget; otherwise skip to the next candidate. Actual cost recorded after.
- **Rate limits:** per-provider token bucket (requests/min, tokens/min from config); on 429, honour `retry-after`, else exponential backoff with full jitter (base 1 s, cap 30 s, max 3 attempts); then fall through.
- **Timeouts:** connect 5 s; read per provider; overall wall-clock cap per call so retries cannot multiply waiting time.
- **Circuit breaker:** 5 consecutive failures opens the provider for 10 minutes; half-open probe after.
- **Local fallback:** if every cloud candidate is skipped, use the route's Ollama entry. If Ollama is down too, the job fails visibly. There are no canned fallback posts.
- **Privacy flag:** `local_only` requests (e.g. analysing vi's private analytics) never leave the machine.
- **Subscriptions are not API access.** Claude Pro/Max and Gemini consumer subscriptions do not include API usage; API keys are billed separately (or use a provider's API free tier where one exists). The system assumes no API access until a key and budget are entered.
- **Determinism for judges:** judges run at the lowest available effort/sampling that holds quality, with a fixed rubric and schema, and are evaluated against a small labelled set (MIGRATION_PLAN Phase 2).

---

## 7. Compliance and safety design

Designed against X's Automation rules and the Original Content Rewards (OCR) terms as published on help.x.com (read 2026-12-01).

| Capability | Status | How it is excluded |
|---|---|---|
| Automated likes | Excluded | No X client exists; no like endpoint or browser code |
| Bulk following/unfollowing | Excluded | Same |
| Unsolicited automated replies | Excluded | The system can draft reply *suggestions* for posts vi pastes in; vi sends them manually, one at a time |
| Automated DMs | Excluded | No DM feature |
| Browser-scripted X interactions | Excluded | No Playwright/Selenium dependency; CI check fails if one is added |
| Engagement manipulation | Excluded | No pods, reciprocal schemes, self-likes; Brand Guardian flags "like/repost/follow/turn on notifications" asks |
| Autonomous publishing | Excluded | Publishing requires a human click in vi's own browser; the app cannot post |
| Posting automatically about trends | Excluded | Trends only produce ideas for human review |

**OCR originality.** X's OCR page says content "created or posted using automated means" is ineligible and that original content must reflect the creator's own voice and perspective. The system therefore treats every agent output as a draft for vi to rewrite, not as finished content. It records how much of the final post was changed by a human (`draft_versions` edit distance) and the dashboard shows it. Whether AI-assisted, human-edited posts are eligible is X's call and is listed in OPEN_QUESTIONS.md; the safe operating rule proposed there is "the idea and final wording are Lokesh's; AI suggests, researches and checks."

**Engagement-bait policy.** OCR terms prohibit repeatedly soliciting likes, replies, bookmarks, follows or reposts. Honest questions are allowed formats, but the Brand Guardian caps explicit asks ("answer in the replies", "comment below") and blocks like/repost/follow asks entirely.

---

## 8. Technical stack evaluation

| Proposed | Verdict | Notes / alternative |
|---|---|---|
| Python 3.12+ | Keep | uv-managed Python 3.13 (the laptop's system Python is 3.14.6; 3.13 has broader wheel support). `requires-python >=3.12` |
| FastAPI | Keep | Mature; Pydantic-native. Run with `uvicorn` bound to 127.0.0.1 |
| SQLite | Keep | WAL mode, FTS5 for search, `sqlite-vec` for optional embeddings. Single user, single machine: Postgres adds operations with no gain. Revisit only if multi-user or remote access is needed |
| ORM / migrations | Add | SQLAlchemy 2.0 + Alembic. SQLModel is thinner but lags SQLAlchemy features |
| Ollama | Keep | Local inference and embeddings. Alternative: LM Studio / llama.cpp server via the OpenAI-compatible adapter |
| Pydantic v2 | Keep | All agent I/O and LLM schemas |
| Modular agent architecture | Keep, plain Python | **No LangChain/LangGraph/CrewAI.** The pipelines are short and deterministic; frameworks add abstraction churn, hide prompts and make cost accounting harder. A 300-line orchestrator over a `jobs` table is enough |
| Structured JSON outputs | Keep | Native schema modes per provider + Pydantic validation + one repair attempt |
| Local persistent memory | Keep | Tables + FTS5 + optional vectors, assembled per call |
| Lightweight dashboard | Jinja2 + HTMX | No SPA build step, no CDN (vendor the HTMX file). Streamlit is faster to prototype but awkward for review workflows and auth |
| Background jobs | Own `jobs` table + one worker | Avoids Redis/Celery. APScheduler optional for cron triggers |
| HTTP client | `httpx` | Timeouts and limits by default |
| Secrets | OS keyring (`keyring`) | `.env` only as fallback, with file permissions checked at startup |
| Quality | `ruff`, `pyright` (or mypy), `pytest`, `hypothesis` for parsers | Pre-commit hooks |
| Packaging | Single repo, `src/lgo/…` | |

Proposed layout:

```
lokesh-growth-os/
  pyproject.toml  uv.lock
  config/ providers.yaml  brand_rules.yaml  pillars.yaml  sources.yaml
  src/lgo/
    api/            # FastAPI routers, templates, static (vendored htmx)
    agents/         # one module per agent + shared prompts/
    orchestrator/   # pipelines, jobs, scheduler
    providers/      # router, budget, ledger, adapters/
    memory/         # assembly, FTS, embeddings
    policy/         # deterministic rules, dedup, lang detect
    db/             # models, alembic/
    importers/      # x_archive, analytics_csv, pasted_posts
  tests/  evals/
  data/ (gitignored)  lgo.db  backups/
```

---

## 9. Risks and trade-offs

| Risk / trade-off | Choice | Consequence |
|---|---|---|
| Manual publishing is slower | Accepted | Volume capped by vi's time; aligns with OCR originality and X rules |
| No scraping means thin competitor data | Accepted | Competitor analysis depends on vi pasting posts or exports; quality over quantity |
| Local models weaker for writing/judging | Route writing/judging to cloud when budget allows | Monthly cost; local fallback lowers quality when budget is exhausted |
| LLM judges agree with LLM writers | Use a different provider or model for judging than writing where possible; validate judges against vi's own approve/reject labels | Needs a labelled set (vi's decisions are the labels) |
| SQLite concurrency | One worker, WAL, short transactions | Not suitable for multiple concurrent users |
| Fact checking without web search tools | Fact Checker only marks claims supported when evidence is attached; otherwise `unverifiable` → human | More `unverifiable` flags; fewer hallucinated "facts" posted |
| Analytics depend on exports | Manual CSV import | Latency of days; no per-minute data (and no need for it) |
| OCR eligibility of AI-assisted posts is unclear | Human-rewrite workflow + edit-distance tracking | Cannot guarantee eligibility; reduces risk |
| ₹0 API budget | Local models only | Writing and judging quality is bounded by what fits in 6 GB VRAM; measured in the Phase 1 benchmark and Phase 2 eval set |

---

## 10. Local inference on verified hardware

| Item | Value | Consequence |
|---|---|---|
| GPU | RTX 3050 6GB Laptop GPU | ~3–4B models fit fully in VRAM with room for context; 7–8B at 4-bit quantisation (~4.5–5 GB) fits tightly with short context; 12B+ spills to CPU RAM and slows sharply |
| RAM | 15.7 GB, often < 2 GB free with Chrome open | Close heavy apps during benchmark and batch drafting; spill-over to RAM is not a reliable plan |
| CPU | i7-13700HX, 24 threads | CPU fallback is usable for small models only |
| Disk | 67 GB free on C: (Ollama default model store) | Two benchmark models (~8 GB) are fine |

No model is assumed to be good enough. The Phase 1 benchmark records latency, VRAM/RAM use and JSON-schema pass rate per model (PHASE1_IMPLEMENTATION_PLAN.md §5).
