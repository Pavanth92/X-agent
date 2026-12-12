# Migration Plan

Date: 2026-12-01. "Migration" here means moving from the reference fleet's *ideas* to a new, clean codebase. No reference code is copied. The original reference project is left untouched.

## 1. Priorities

1. **Containment** before anything else (account and credential safety).
2. **Foundation** that makes cost, quality and provenance measurable (DB, provider ledger, schemas).
3. **One end-to-end pipeline** from idea to manually posted, before adding more agents.
4. **Feedback loop** (analytics import → insights → strategy) once there are enough posts to measure.
5. Research agents last: they are the least valuable until the core loop works.

## 2. Old → new mapping

| Reference element | Disposition | New component | Phase |
|---|---|---|---|
| agent29 generate-6 + judge + threshold | Re-implement with schemas | Editor Agent + writers | 2 |
| agent29 `_fact_ok` | Re-implement + unit tests | Fact Checker deterministic stage | 2 |
| agent29 `make_puzzle` (blind solver) | Re-implement + deterministic arithmetic check | Puzzle Generator | 2 |
| agent29 `NEWSY` filter, "no invented statistics" | Rules in `brand_rules.yaml` | Brand Guardian | 2 |
| agent29 `_ngrams` overlap | Re-implement | Brand Guardian originality check | 2 |
| agent29 topic lists (angles, dev pains, questions, takes) | Reviewed seed data, engagement-bait removed | `pillars.yaml`, idea seeds | 2 |
| agent17/18 language detection | Re-implement + tests | `policy/lang.py` | 2 |
| agent29 `TREND_CHECK` SAFE/SKIP | Re-implement | Trend Discovery gate | 5 |
| agent28 analytics capture (scraped responses) | Replace with manual CSV/archive import | Analytics importers + agent | 4 |
| agent33 dashboard concept | Rebuild without LLM actions, with CSRF/Host checks | Dashboard | 3 |
| x_reply_budget X-day (05:30 IST) | Reuse the boundary for reporting | Analytics bucketing | 4 |
| Everything else (browser, engagement agents, supervisor, mailer, persona, power settings) | Discard | none | none |

## 3. Phases

### Phase 0: Containment (day 0, vi) — status 2026-12-01: agent17 identity UNKNOWN; nothing running on LAPTOP-CFCMSKJN; legacy copies with `browser_profile` still present on that laptop (OPEN_QUESTIONS Q14)
- Stop any reference agents running on accounts vi controls.
- Rotate credentials (SECURITY_REVIEW §0). Remove `browser_profile/` from the shared folder.
- Keep the reference folder read-only as an archive; do not run it.
- **Exit:** vi confirms the items in SECURITY_REVIEW §0.

### Phase 1: Foundation (≈ 1 week) — **revised 2026-12-01**
- Repo skeleton (`uv`, `ruff`, `pyright`, `pytest`, pre-commit), config loading, keyring secrets.
- SQLite schema v1 with Alembic: `accounts`, `sources`, `source_items`, `ideas`, `drafts`, `draft_versions`, `claims`, `claim_checks`, `reviews`, `approvals`, `publications`, `llm_calls`, `budgets`, `jobs`, `runs`, `audit_log`, `memory_notes`, `voice_profile`, `brand_rules`, `pillars`.
- Provider layer: router, budget gate, ledger, timeouts, bounded retries, structured-output validation; adapters for **Fake** and **Ollama only**. ~~One cloud provider~~ removed: the approved API budget is ₹0 (IMPLEMENTATION_DECISIONS E1). Cloud entries exist in config as disabled, and the gate rejects them before transmission.
- Job table + single worker (on demand, no background service); orchestrator with one demonstration pipeline (manual idea → validated structured output → saved → ledger → dashboard).
- Minimal dashboard: system status, model availability, provider config, jobs, runs, usage/budget, security status. Host check, CSRF, CSP, vendored HTMX.
- Ollama benchmark of one ~3–4B and one ~7–8B model on the RTX 3050.
- **Exit:** the Phase 1 acceptance criteria in PHASE1_IMPLEMENTATION_PLAN.md §7 all pass. A cloud request with budget 0 is rejected before any network call, in a test.
- **Not in Phase 1:** any X integration (see X_INTEGRATION_DECISION.md), writers, judges, analytics, embeddings.

### Phase 2: Drafting pipeline (≈ 1–2 weeks)
- Content Idea Agent (manual ideas + seed topics first), Humour Writer, Technology Writer, Puzzle Generator, Editor, Fact Checker, Brand Guardian.
- `voice_profile` v1 from vi's questionnaire and 20–50 of Lokesh's own posts.
- Deterministic policy library: length, dedup (normalised text + n-gram + optional embedding similarity against `publications`), banned phrases, engagement-bait caps, language detection.
- **Eval set:** 60–100 labelled drafts (vi marks good/bad with a reason) to calibrate the Editor's rubric and the Brand Guardian. Track judge agreement with vi.
- **Exit:** for 20 ideas, ≥70% of top drafts are rated "usable with light edits" by vi; 0 unsupported factual claims reach `in_review` without a flag; puzzles have 0 wrong answers on a 30-puzzle test set.

### Phase 3: Review dashboard and manual publishing (≈ 1 week) — *publishing helper needs a separate decision (X_INTEGRATION_DECISION §5)*
- Jinja2 + HTMX UI: idea board, draft view with versions and diffs, scores and flags, approve/reject with reason, ready-to-post queue, copy + open compose intent, "mark published" with URL.
- CSRF, Host check, CSP, no CDN.
- **Exit:** vi completes a full day of drafting → approving → posting manually → logging URLs using only the dashboard; every decision is in `audit_log`.

### Phase 4: Analytics loop (after ≥ 3–4 weeks of posting)
- Importers: X archive (`tweets.js`) for own history; analytics CSV export(s) vi downloads.
- Analytics Agent (mostly SQL): per-pillar/format/hour medians with n and spread; experiment readouts.
- Strategy Agent weekly plan citing `insights` rows; memory notes for decisions.
- **Exit:** weekly plan generated with explicit sample sizes and at least one experiment concluded or extended.

### Phase 5: Research agents
- Intelligence Agent normalisation for all imports and feeds.
- Trend Discovery over allowlisted public sources (Hacker News API, GitHub, arXiv, chosen RSS), with the SAFE/SKIP gate.
- Competitor Research Agent over pasted/imported reference posts only.
- **Exit:** ideas sourced from trends are approved at a rate no worse than manual ideas over two weeks.

### Phase 6: Hardening
- Backups and restore test; log redaction; dependency audit; budget alerting; performance on vi's hardware; documentation.

## 4. Implementation sequence (first ten tickets)

1. Repo scaffold, tooling, CI with "no browser automation" and "no x.com client" checks.
2. Config + keyring secrets + startup checks.
3. DB models v1 + Alembic baseline.
4. Provider interfaces, fake adapter, ledger, budget gate (tests first).
5. Ollama adapter with JSON-schema output.
6. ~~Cloud adapter #1~~ FUTURE: only after a non-zero API budget is approved.
7. Jobs table, worker, orchestrator.
8. Policy library: normalisation, dedup, language detection, length, banned phrases.
9. Humour Writer + Editor (generate-N → judge → rewrite) end-to-end into `draft_versions`.
10. Minimal review page (list drafts, approve/reject).

## 5. Risks during migration

| Risk | Mitigation |
|---|---|
| Temptation to reuse reference code "just for posting" | CI checks; architecture has no X client to plug into |
| Cloud spend grows unnoticed | Default budget 0; ledger visible on dashboard; local fallback |
| Weak local model quality on vi's hardware | Measure on the Phase 2 eval set before routing writing to local |
| Strategy built on too little data | Insights require n; Strategy Agent cannot cite insights with n below threshold |
| OCR eligibility uncertainty | Human-rewrite workflow; edit-distance tracking; decision recorded by vi (Q8) |
| vi's time is the bottleneck | Keep the review queue small with a configurable cap (size still open, Q12); no daily posting quota; batch reviewing |
| ₹0 budget limits model quality | Benchmark local models in Phase 1; measure on the Phase 2 eval set; revisit budget only by vi's decision |
