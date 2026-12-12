# Content Studio and Optimisation Engine (Phase 2.3)

Date: 2026-12-01. Branch `phase2`. Local-first, qwen3:4b, cloud budget ₹0, no X automation.

## 1. What was implemented

| Area | What it does |
|---|---|
| **Content packages** | The unit of work. One package per opportunity: title, niche, pillar, audience, objective, source and evidence, chosen format, primary post, thread, CTA, asset needs, quality scores, experiment, strategy version, status, suggested time, performance. Statuses: in review → approved → awaiting assets → ready → published, or saved for later / rejected by planner / rejected |
| **Format planner** | A planning step reads the source, says why it matters, and picks one of 15 formats (single post, thread, news update, paper breakdown, tool review, tutorial, analysis, infographic, comparison graphic, diagram, video script, video storyboard, resource collection, build-in-public update, discussion), or saves/rejects the idea. Deterministic guards override it: build-in-public needs verified project facts (none exist, so it is saved for later); headline-only sources cannot get detailed formats; engagement-bait or first-person CTAs are removed |
| **Threads** | Thread-type formats get 2–5 follow-up posts; every post passes the same checks as single posts (no first person, numbers and quotes from the source, no copying); failing posts are dropped, and fewer than 2 survivors turn the package back into a single post |
| **Creative Studio** | Structured briefs (image, infographic, chart, diagram, comparison, video script, storyboard, thumbnail): message, hierarchy, layout, dimensions, ratio, typography, brand style, must-include facts (each needs a verbatim source quote, otherwise dropped), must-not list (no logos, no invented stats/quotes/findings, no real faces, no owner claims), alt text, caption, scenes for video. Manual handoff ("copy brief as a prompt"), then upload: PNG/JPEG/GIF/WebP checked by magic bytes, ≤ 10 MB, stored under `data/assets/<package>/<hash>`, provider and settings recorded. Providers are replaceable; none is connected |
| **Optimisation engine** | Learns from review decisions, rejection reasons, edits, time to decision, and manually entered metrics. Changes only three things: niche allocation, post-style priorities, and guidance lines from a fixed human-written library. Conservative: minimum 5 reviews per arm, 15% exploration floor, max 10-point move per run, median-split performance signal (no single viral post dominates), exposure guard (≥ 200 impressions), flagged inaccurate/misleading posts count as failures. Every change is a new strategy version with its evidence; manual rollback to any version; automatic rollback when approvals drop (≥ 10 reviews before and after, ≥ 90% probability, ≥ 15-point drop). Archiving a niche is only ever a recommendation for you to approve |
| **Autonomy policy** | Automatic / needs approval / never lists shown in the dashboard and enforced in code (`strategy/policy.py`): the optimiser cannot write any other setting |
| **Strategy-driven runs** | "Queue strategy-driven run" lets the active strategy allocate drafting capacity across all active niches and produces full packages |
| **Analytics** | Compare by niche, pillar, package format, post style, hook type, visual vs text, thread vs single, publication time (IST buckets), source category, topic. Three separate tables: editorial quality, audience performance, business performance. Every figure shows n; coverage and low-exposure exclusions are shown |
| **Research desk** | Recent items with publisher, source category, published and retrieved dates, timeliness, confidence (headline-only = low), and which niches picked them |
| **Idea backlog** | Saved-for-later ideas (re-queue or discard) and topics waiting to be drafted |
| **Editorial calendar** | Planned, approved, awaiting assets, ready, published. Ready items show copy buttons for each post, thread order, source, media, disclosure, a publication checklist, a suggested time (spaced ≥ 3 h) and "Mark published" |
| **Review feedback** | Approve with an optional edit (checked: no first person, no numbers missing from the source, ≤ 280 chars). Rejection reasons are categorised (generic, inaccurate, off-topic, tone, length, weak hook) |
| **Performance** | Adds link clicks, conversions and revenue (₹), plus a quality flag (inaccurate/misleading) for published posts |
| **Monetisation** | Opportunities (affiliate, sponsorship, service, digital product, lead generation) with partner and disclosure (required for affiliate/sponsorship); link to packages (disclosure shown with the copy text); commercial signal per niche from entered link clicks, conversions and revenue |
| **Dashboard** | 12 areas: Overview, Strategy & niches, Research desk, Idea backlog, Content Studio, Creative Studio, Calendar, Review, Analytics (+ Experiments, Results), Optimisation history, Monetisation, Settings & usage |

## 2. Deliberately deferred

| Item | Why |
|---|---|
| Scheduled (unattended) optimiser and pipeline runs | Windows Task Scheduler is milestone 9; runs start from the dashboard or `lgo worker` |
| Image/video provider integration (e.g. Gemini) | Needs an API key and a budget; a consumer subscription does not grant API access. The brief/asset model stores provider and settings so one can be plugged in later |
| Rendering graphics or videos inside LGO | Out of scope at ₹0; manual handoff instead |
| Fetching full articles behind Hacker News links | Needs new allowlisted hosts per publisher; HN items stay headline-only, low confidence |
| Per-niche relevance scores for every item | Relevance is recorded as "picked by niche"; a scored matrix needs one model call per item per niche |
| Statistical significance tests | Explainable Beta posteriors and median splits only, as requested |
| Hook-type allocation and timing-based scheduling | Analysed and displayed; not yet fed back automatically (too little data) |

## 3. Database migrations

- `0004_content_studio_strategy_monetisation`: `content_packages`, `creative_briefs`, `creative_assets`, `strategy_versions` (one active, seeded v1), `strategy_recommendations`, `monetisation_opportunities`; `post_metrics.link_clicks / conversions / revenue_minor`; `publications.quality_flag / package_id`. Downgrade is destructive (documented). The live DB was backed up to `..\lgo-backups\lgo-pre-0004-20261201.db` before upgrading.

## 4. Operating it

```
cd <repository folder>
uv sync --locked
uv run lgo serve            # http://127.0.0.1:8765/
```

1. Overview → **Queue strategy-driven run**, then **Run next job now** (or `uv run lgo worker`).
2. **Review**: approve (optionally edit) or reject with a reason; reasons teach the optimiser.
3. **Creative Studio**: copy a brief into an authorised design tool, upload the image.
4. **Calendar**: copy, post by hand on X, then **Mark published** with the link.
5. **Performance**: add or update numbers later; flag a post if it turned out inaccurate.
6. **Optimisation**: **Run optimiser now** after a batch of reviews; read what changed and why; roll back if you disagree.

## 5. First live results (qwen3:4b, 2026-12-01)

Five strategy-driven runs, ₹0. The planner saved 3 ideas for later and rejected 1 (all single-post plans) with the first prompt; after a prompt adjustment it created a news-update package that reached review (score 4.88). The optimiser made no change: only 7 reviewed drafts exist, all in the general lane, below the 5-per-niche threshold. The daily limit of 13 drafts was reached.

## 6. Known limitations

1. **qwen3:4b plans conservatively** and rarely picks threads or visuals on its own; most formats are exercised in tests, not yet live.
2. **The optimiser needs data**: with fewer than 5 reviewed drafts per niche or format it changes nothing. That is by design.
3. Same small model plans, writes and judges; no external calibration yet beyond your decisions.
4. Engagement analysis depends entirely on numbers you type in; link clicks/conversions/revenue are optional.
5. Suggested times are fixed default slots, not learned.
6. Asset files remain on disk after a downgrade or package deletion.
7. The Studio shows the primary post; other selected candidates remain in the Review queue as alternatives.

## 7. A realistic next milestone

**Milestone 9: Windows scheduling and recovery.** Register `lgo tick` in Windows Task Scheduler (start at logon, run research/drafting and the optimiser on a schedule, resume after sleep without catch-up bursts), a persistent dashboard service, daily summary report, and critical-error notification. That turns today's button-driven loop into the unattended daily cycle; publishing stays manual until the X API decision and budget are settled.
