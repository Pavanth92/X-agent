# Phase 2 Implementation Plan: Content Intelligence

Status: **PROPOSAL, not approved.** Date: 2026-12-01. Nothing in this document is implemented.
Companion documents: PHASE2_EVALUATION_DESIGN.md, PHASE2_DATA_REQUIREMENTS.md, PHASE2_SCHEMA_PROPOSAL.md, PHASE2_DEPENDENCY_SECURITY.md, PHASE2_DECISIONS.md.

## 0. Scope in one paragraph

Phase 2 adds a content-intelligence layer on top of the Phase 1 foundation: it finds topics and evidence from allowlisted public sources, turns them into angles and drafts, checks every factual and first-person claim, edits for quality, and scores itself against examples vi has labelled. It can run on a schedule without vi starting each task. Its last step is always the **review queue**. It never publishes, never touches X, and never uses a cloud model while the cloud budget is ₹0.

## 1. Autonomy levels

"Eventually autonomous" is made concrete as levels. Each level needs vi's approval; Phase 2 targets **L2**.

| Level | What runs without vi | Phase |
|---|---|---|
| L0 | Nothing; vi presses "run" | Phase 1 (today) |
| L1 | Scheduled research: fetch allowlisted sources, extract evidence | Phase 2 |
| **L2** | L1 + scheduled ideation, drafting, checking and editing into the review queue, capped per day | **Phase 2 target** |
| L3 | L2 + automatic retirement of stale drafts, weekly strategy notes | Phase 4–5 |
| L4 | Any action outside the machine (posting, replies) | **Not planned.** Requires the unresolved X decision (OPEN_QUESTIONS Q8) and X_INTEGRATION_DECISION §5 |

Hard rule at every level: the scheduler can only enqueue job kinds from a fixed allow-list. No job kind exists that talks to X.

## 2. What Phase 1 already provides and is reused

| Phase 1 piece | Phase 2 use |
|---|---|
| `jobs` queue, atomic lease, bounded retry, run history | All capabilities run as jobs; extended with idempotency keys and step checkpoints |
| Provider router, budget gate, ledger | Every model call; ₹0 cloud gate unchanged |
| Ollama `qwen3:4b` (think off) | Default model for all tasks; `qwen3:8b` only for side-by-side evaluation |
| `drafts`, `draft_versions`, `claims`, `claim_checks`, `reviews`, `voice_profile`, `brand_rules`, `memory_notes` | Used as designed; small column additions (PHASE2_SCHEMA_PROPOSAL.md) |
| Dashboard with Host/CSRF/CSP | New pages: sources, review queue, profile facts, labelling, evaluation results, schedules |
| Security tests | Extended: outbound-fetch allowlist, injection corpus, fabricated-claim corpus |

## 3. Pipeline overview

```mermaid
flowchart LR
  subgraph Scheduled["Scheduled (L1/L2) or manual"]
    R[Research Agent] --> S[Content Strategist]
    S --> W[Draft step<br/>(Strategist writer mode)]
    W --> F[Fact Checker]
    F --> B[Brand Guardian]
    B --> E[Editor]
    E --> F2[Re-check:<br/>Fact + Brand on edited text]
  end
  F2 --> Q[(Review queue<br/>status in_review)]
  Q --> H{{vi approves / edits / rejects}}
  H --> L[(labels for Evaluator)]
  EV[Evaluator] -. runs pipeline on eval set .-> S
  EV --> M[(eval_runs / eval_results)]
```

Ordering rationale: the Editor runs after the checkers so it can fix what they flag, and the checkers run again on the edited text, because an edit can introduce a new claim.

## 4. Capabilities

Every capability is a plain Python module with typed Pydantic input and output, called by the orchestrator as a pipeline step. None is a long-running process. All model output is data: stored, validated, shown; never executed.

### 4.1 Research Agent (topic discovery, evidence retrieval, provenance)

| Aspect | Specification |
|---|---|
| Inputs | Enabled rows in `sources` (allowlisted public feeds/APIs vi approves), manual imports (pasted URL + text, or pasted text with a citation), `pillars` |
| Outputs | `source_fetches` (one row per HTTP request: URL, status, bytes, hash, timestamps), `source_items` (normalised text, `published_at`, `fetched_at`, `content_hash`, `untrusted=true`), `evidence_snippets` (exact quoted spans with character offsets into a stored item), `topics` (candidate topics with supporting item ids and a score) |
| How | Deterministic fetch and parse (no model). Model used only to (a) label an item with pillar(s) and (b) propose topics from a batch of items, with output schema requiring item ids. Retrieval for later steps uses SQLite FTS5 over `source_items` and `evidence_snippets` |
| Provenance | Every snippet keeps `source_item_id`, `start`, `end`, `url`, `fetched_at`, `content_hash`. A snippet is valid only if `item.text[start:end] == snippet.text` (checked in code) |
| Failure modes | Source down / 4xx / 5xx; slow or huge responses; malformed feeds; duplicate items; content changes at same URL; prompt injection inside fetched text; host redirecting to a non-allowlisted or private IP; model inventing an item id; model topic with no supporting items |
| Controls | GET only; host allowlist from `sources`; redirects re-checked against allowlist; private/loopback/link-local IPs blocked after DNS resolution; 2 MB and 15 s caps; per-host rate limit; robots.txt honoured; dedup by `(source_id, external_id)` and `content_hash`; any id the model returns must exist or the output is rejected |
| Tests | Fetch client with `httpx.MockTransport`: non-allowlisted host refused before connect, redirect to private IP refused, size cap, timeout; parser fixtures for RSS/Atom/HN/arXiv/GitHub JSON; snippet offset integrity; idempotent re-fetch produces no duplicates; injection corpus items cannot change config or enqueue jobs |
| Acceptance | 100% of snippets pass offset integrity; 0 requests to non-allowlisted hosts in tests and in a 7-day log review; re-running a fetch job for the same slot creates 0 new rows; topic proposals reference only existing item ids (schema-enforced) |

### 4.2 Content Strategist (angles, hooks, outlines, opportunities; also writes candidate drafts)

| Aspect | Specification |
|---|---|
| Inputs | `topics` + their evidence snippets, `pillars`, verified `profile_facts`, current `voice_profile`, recent `publications` and rejected drafts (to avoid repeats), approved examples |
| Outputs | `ideas` (angle, pillar, format, why-now, required evidence ids, personal-detail questions), then N draft candidates per idea in `drafts`/`draft_versions` with `claims` that cite `evidence_snippets` or `profile_facts` |
| How | Two prompts: ideation (structured `IdeaBrief` v2) and drafting (structured `DraftCandidate`: text + list of claims each with `support_ref`). First-person statements must cite a `profile_fact` id or be phrased as a question to Lokesh |
| Failure modes | Generic angles (seen in Phase 1 benchmark); category labels instead of angles; invented first-person experience; claims without support refs; near-duplicate of a past post or of source text; engagement bait; schema-valid but empty content |
| Controls | Field-level constraints (angle must be a sentence ≥ 6 words, hook ≤ 200 chars); supports must reference existing ids; daily cap on ideas and drafts (config); duplicate check vs `publications` and recent drafts before saving |
| Tests | Fake-provider tests for each failure mode (fixtures, clearly marked synthetic); support-ref validation; caps respected under retries; idempotency (same idea + same slot → no duplicate drafts) |
| Acceptance | Measured by the Evaluator (PHASE2_EVALUATION_DESIGN.md §4): hook-quality and originality at or above thresholds vi approves; 0 drafts reach review with a first-person claim lacking a `profile_fact` ref |

### 4.3 Brand Guardian (consistency with verified background and voice)

| Aspect | Specification |
|---|---|
| Inputs | Draft version text + its claims; `profile_facts` (only rows vi marked verified); `voice_profile`; `brand_rules` |
| Outputs | `reviews` row (reviewer `brand_guardian`, verdict pass/warn/fail, reasons), `claim_checks` for first-person claims (method `profile_fact_match`) |
| How | Stage 1 deterministic: first-person detector (pronoun + experience/achievement/opinion verb patterns, e.g. "I built", "my startup", "we launched", "I think"), banned phrases, engagement-bait regex, hashtags, length, banned topics. Stage 2 model: for each first-person sentence, does a cited `profile_fact` support it (entailment, structured yes/no/unclear + quote)? Stage 3 voice: style features (sentence length, casing, emoji/hashtag use, reading level) compared with vi-approved examples; model rubric score is advisory only |
| Failure modes | Missed first-person claim phrased indirectly ("after shipping three apps…"); false positive on generic "you/we"; profile fact stale; model says "supported" without a quote |
| Controls | Any first-person claim without a verified fact = **fail** (blocks approval unless vi overrides with a reason). "Supported" requires a quoted span from the fact text. Opinions attributed to Lokesh also require a fact of kind `opinion` |
| Tests | Fabricated-claim corpus (PHASE2_EVALUATION_DESIGN.md §3.3): ≥ 60 synthetic sentences covering direct, indirect, plural and opinion forms, each labelled; must catch them; plus negative examples that must pass |
| Acceptance | Invented-first-person detection recall ≥ 0.95 on the corpus; false-positive rate ≤ 0.10 on approved real posts; 0 such claims reach `in_review` without a fail flag |

### 4.4 Fact Checker (unsupported claims, source quality, uncertainty)

| Aspect | Specification |
|---|---|
| Inputs | Draft version, its `claims`, cited `evidence_snippets`, `source_items`, source quality tier |
| Outputs | `claim_checks` per claim: verdict supported / unsupported / unverifiable / contradicted, `method`, `evidence` links, `confidence` (low/medium/high), `source_tier`; one `reviews` row summarising |
| How | 1) Claim extraction (model, schema) + deterministic extraction of every number, date, percentage, currency and proper noun. 2) Deterministic checks: each number in the draft must appear in a cited snippet (normalised); dates must not be in the future relative to source. 3) Entailment judge (model) per claim vs cited snippet, must quote the supporting span. 4) Source tier from config (e.g. primary docs/papers > reputable outlets > blogs > forums). 5) Anything without evidence = `unverifiable`, never "supported" |
| Failure modes | Extraction misses a claim; judge over-trusts paraphrase; snippet out of context; stale source; circular citation (draft cites itself); hallucinated quote |
| Controls | Quotes from the judge are verified to exist verbatim in the snippet; unknown → unverifiable; claims about events newer than the newest source flagged; `news` claims need tier ≤ 2 or two independent sources |
| Tests | Labelled claim set from real sources (PHASE2_EVALUATION_DESIGN.md §3.2) incl. altered numbers, swapped entities, unsupported generalisations; quote-verification tests; deterministic number check unit tests |
| Acceptance | Unsupported-claim recall ≥ 0.90 and precision ≥ 0.80 on the labelled set; 0 hallucinated quotes accepted; number mismatch detection 100% on the synthetic numeric set |

### 4.5 Editor (clarity, originality, writing quality)

| Aspect | Specification |
|---|---|
| Inputs | Draft candidates for an idea + checker results + voice profile |
| Outputs | Ranked candidates (`reviews` with rubric scores), one rewritten `draft_version` (author `agent:editor`, parent link, diff), originality scores |
| How | Rubric (clarity, specificity, hook strength, length fit, voice fit) scored by the model with a fixed schema; deterministic originality: word 5-gram overlap and normalised edit similarity vs (a) Lokesh's past posts, (b) imported reference posts, (c) the source text itself; rewrite constrained to keep every claim and citation (claims re-extracted and diffed after rewrite) |
| Failure modes | Rewrite adds a new claim or drops a citation; rewrite drifts in voice; judge prefers its own style; copying phrasing from a source or a competitor |
| Controls | After rewrite the Fact Checker and Brand Guardian run again (§3); if the claim set changed without support, the rewrite is discarded and the pre-edit version kept; overlap above threshold = fail |
| Tests | Rewrite-introduces-claim fixture must be discarded; overlap metric unit tests; ranking stability (same input, temperature 0 → same order) |
| Acceptance | Editor's top pick agrees with vi's preferred candidate at a rate vi approves (target ≥ 0.6 on pairwise labels); 0 edited versions with new unsupported claims |

### 4.6 Evaluator (measurable quality against human labels)

| Aspect | Specification |
|---|---|
| Inputs | Versioned eval datasets (`eval_datasets`, `eval_examples`, `eval_labels`), a pipeline configuration (model, prompts version, thresholds) |
| Outputs | `eval_runs` (config hash, git commit, dataset version, started/finished) and `eval_results` (per example, per metric), summary report under `data/eval/` and on the dashboard |
| How | Runs the real pipeline steps (through the real router and ledger) on each example; computes metrics defined in PHASE2_EVALUATION_DESIGN.md; compares with the previous accepted run (regression gate) |
| Failure modes | Overfitting prompts to a small set; label noise; judge model grading itself; nondeterminism making runs incomparable |
| Controls | Held-out split never used while tuning prompts; temperature 0 for judges; each run stores config hash and git commit; minimum sample sizes reported with every metric; LLM-judge scores reported only next to their agreement with vi's labels |
| Tests | Metric functions unit-tested on hand-computed fixtures; a run on a 5-example fixture dataset with the fake provider is deterministic |
| Acceptance | `lgo eval` reproduces the same deterministic metrics on the same commit/config; report lists every metric in the evaluation design with n and confidence interval |

## 5. Scheduling (safe, resumable)

| Element | Design |
|---|---|
| Schedules | New `schedules` table: `name`, `job_kind` (allow-listed), `interval` or daily time in IST, `enabled`, `daily_cap`, `last_slot` |
| Trigger | `lgo tick` (one-shot): compute due slots → enqueue with idempotency key `"{schedule}:{slot}"` → run worker until idle or time budget spent → exit. It can be run manually, from the dashboard, or by Windows Task Scheduler (**needs vi's approval**, PHASE2_DECISIONS.md) |
| Idempotency | `jobs.idempotency_key` unique; enqueue is `INSERT … ON CONFLICT DO NOTHING`. A missed slot (laptop asleep) is caught up once, not once per missed interval |
| Resume after failure | Pipelines are split into steps recorded in `run_steps` (step name, status, output ref, attempt). On retry the worker skips completed steps and reuses their stored outputs. Every write is keyed (unique constraints) so a repeated step cannot duplicate rows |
| Crash safety | Expired leases are re-leased (Phase 1). Steps commit their output and their `run_steps` row in one transaction |
| Limits | Daily caps per schedule; wall-clock budget per tick; GPU contention avoided by concurrency 1 |
| Stop switch | A single `automation_enabled` flag in config (file, not DB, so model output cannot flip it) disables all schedules |

## 6. Implementation sequence (after approval)

| # | Step | Depends on | Exit check |
|---|---|---|---|
| P2-1 | Migration 0002 (schema proposal) + job idempotency + `run_steps` | — | migration tests, idempotent enqueue tests |
| P2-2 | Profile facts + data import (pasted posts, X archive `tweets.js`, approved examples) + labelling UI | P2-1, vi's data | vi can enter facts and label 20 posts in the dashboard |
| P2-3 | Evaluator skeleton + metric library + fixture dataset | P2-1 | deterministic metric tests |
| P2-4 | Brand Guardian (deterministic first, then model stage) | P2-2, P2-3 | fabricated-claim corpus thresholds |
| P2-5 | Fact Checker | P2-3 | labelled claim-set thresholds |
| P2-6 | Safe fetch client + Research Agent (manual import first, then feeds) | P2-1, source approvals | SSRF/allowlist tests, provenance integrity |
| P2-7 | Content Strategist (ideas → drafts with support refs) | P2-4, P2-5, P2-6 | eval run |
| P2-8 | Editor | P2-7 | eval run |
| P2-9 | Review queue UI (approve/edit/reject with reason → labels) | P2-7 | vi completes a session |
| P2-10 | Scheduler (`lgo tick`, schedules UI); OS scheduling only if approved | P2-1..P2-9 | resume-after-kill test |
| P2-11 | Full evaluation run, security review, Phase 2 report | all | acceptance table |

Checkers are built **before** the writers so the writers can never produce unchecked output, and so the Evaluator exists before prompts are tuned.

## 7. Phase 2 acceptance (summary)

- All capability acceptance criteria in §4 met on the held-out split, with n reported.
- `uv run pytest`, Ruff, Pyright pass; injection and fabricated-claim test suites pass.
- Cloud budget gate unchanged: a test proves 0 transmissions for cloud routes.
- A scheduled `lgo tick` killed mid-run and restarted completes without duplicate rows.
- 0 network requests outside the source allowlist and the loopback Ollama.
- No X client, credentials or publishing code (security tests unchanged and passing).
- vi signs off a review session where every draft in the queue shows its evidence and flags.

## 8. Out of scope for Phase 2

Publishing or any X interaction; analytics importers (Phase 4); cloud models; embeddings/vector search (FTS5 first; revisit with eval data); multi-user access.
