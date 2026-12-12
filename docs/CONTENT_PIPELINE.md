# Content Pipeline (Phase 2 milestone, 2026-12-01)

Research → topics → 5 candidates per topic → independent evaluation → best candidates into a human review queue. Nothing is published.

## How it works

| Step | What happens | Model? |
|---|---|---|
| 1. Research | `SafeFetcher` reads the approved sources in `config/sources.yaml` (defaults: Hacker News front page, arXiv cs.AI, GitHub Changelog). https only, allowlisted hosts, DNS resolved first and the connection pinned to a validated public IP (TLS still verifies the hostname), redirects re-checked, no userinfo, 2 MB / 15 s caps, per-source minimum interval. Items stored as untrusted `source_items`; every request logged in `source_fetches` | No |
| 2. Topics | The model picks up to N recent unused items worth posting about. It can only refer to items by number; unknown numbers are discarded | qwen3:4b |
| 3. Candidates | 5 posts per topic in 5 styles, each with its factual claims and a verbatim supporting quote from the source | qwen3:4b |
| 4. Evaluation | **Code checks:** length ≤ 280, no first-person wording (no verified profile facts exist yet), every number must appear in the source, every claim quote must be found verbatim in the source, no engagement bait, ≤ 35% 5-gram overlap with the source, ≤ 50% with recent drafts. **Independent judge** (separate call, temperature 0, sees only source + post texts): hook, readability, relevance 1–5 and supported/unsupported/unclear facts | qwen3:4b (judge) |
| 5. Selection | Candidates that fail any gate are kept as `needs_changes` with the reasons. Of the rest, the best 2 per topic with score ≥ 3.2 go to `in_review`. Score = 0.35 hook + 0.25 relevance + 0.2 readability (judge and rule average) + 0.2 originality | No |
| 6. Review | Dashboard → **Open review queue**: post, scores, claim verdicts, flags, source. Approve or reject (reason optional). Approval records a decision only | No |

Limits (`config/automation.yaml`): 13 selected drafts per IST day, pause at 26 waiting, 4 topics per run, stop switch `automation_enabled: false`.

Every model call is in `llm_calls` with `step` and `prompt_version`; every candidate has a `reviews` row with its scores and reasons.

## Running it

Dashboard → **Queue research + drafting run** → **Run next job now**. A run of 4 topics takes about 2.5–4 minutes on the RTX 3050.

## First live results (2026-12-01, qwen3:4b, ₹0)

| Run | Prompt | Items fetched | Topics | Candidates | Selected | Main rejection reasons |
|---|---|---|---|---|---|---|
| 1 | content-v1 | 32 (HN 12, arXiv 10, GitHub 10) | 4 | 20 | 0 | posts over 280 characters (14), pasted source quotes into the post (copying, 12), near-duplicates |
| 2 | content-v2 (length + "no quotes in the post") | 0 new (interval) | 4 | 20 | 7 | judge: unsupported facts (4), judge numbering mismatch (4, fixed since), first person (1) |

Model usage across both runs: 18 calls, all ₹0. Average latency: candidates 31 s, judge 13 s, topic pick 17 s.

## Known limitations

1. **Judge and writer are the same 4B model.** Scores are not yet calibrated against vi's own approvals; treat totals as a ranking aid, not a quality measurement.
2. **Hacker News evidence is thin:** only the title (and text for Ask/Show HN) is stored; linked articles are not fetched. Claims from HN topics are therefore rarely supported.
3. **No personal angles yet.** With no verified profile facts, any first-person sentence is rejected, so posts are impersonal (questions, takeaways, explainers).
4. **Originality is checked against the source and recent drafts only**, not against Lokesh's past posts (archive not imported yet).
5. **Quality is uneven:** some selected posts are generic (for example a broad question about Copilot). vi's approve/reject reasons are stored for later tuning.
6. **No editor rewrite step yet:** the best candidate is selected as written.
7. **Runs are manual** (dashboard button or `lgo worker`); Windows scheduling is milestone 9.
8. **Rejected candidates are visible only in the database**, not on the review page.
9. Source list is a default chosen by Claude, pending vi's choice.
