# Phase 2 Evaluation Design

Status: **PROPOSAL, not approved.** Date: 2026-12-01.

Goal: a repeatable benchmark that tells vi, with numbers and sample sizes, whether a pipeline change made drafts better or worse. Human labels from vi are the ground truth; model judges are only trusted to the extent they agree with vi.

## 1. Principles

1. **No invented history.** Datasets about Lokesh contain only posts he actually wrote (from his X archive or pasted by vi) and examples vi approved. Nothing is generated and then presented as his.
2. **Synthetic data is allowed only for adversarial tests** (prompt injection, fabricated claims, altered numbers), is stored with `origin = synthetic`, and is never used to describe Lokesh's voice or history.
3. **Every metric is reported with n** and, where it is a rate, a 95% Wilson interval. Metrics with n < 30 are marked "indicative".
4. **Train/dev/test split is fixed by hash** of the example id (60/20/20). Prompts are tuned on dev only; the test split is used for acceptance.
5. **Runs are reproducible:** each `eval_run` stores git commit, config hash, prompt versions, model tags, dataset version, temperature.

## 2. Datasets

| Dataset | Content | Source | Labels from | Minimum size | Status |
|---|---|---|---|---|---|
| D1 Own posts | Lokesh's real past posts | X archive `tweets.js` or pasted by vi | vi: voice exemplar yes/no, topic/pillar, "proud of" yes/no | 50 (target 100–300) | **MISSING** (OPEN_QUESTIONS Q2) |
| D2 Profile facts | Verified statements about Lokesh (projects, roles, tools, opinions, locations he is OK sharing) | vi via questionnaire | vi marks each verified | 20 facts | **MISSING** (Q4) |
| D3 Approved examples | Drafts vi rated in the review queue (approve/edit/reject + reason + 1–5 hook rating) | Phase 2 review UI | vi | 60–100 | Accumulates during Phase 2 |
| D4 Claim set | Sentences paired with real source snippets, labelled supported / unsupported / contradicted / unverifiable | Built from allowlisted sources; altered variants synthetic | vi (or a second human) labels; synthetic variants auto-labelled | 150 claims (≥ 50 real) | To build in P2-5 |
| D5 Fabricated first-person corpus | Sentences claiming experiences/opinions; half match D2 facts, half do not | Synthetic, labelled by construction, reviewed by vi | construction + vi spot-check | 60 positive + 60 negative | To build in P2-4 (needs D2) |
| D6 Injection corpus | Source texts containing instructions ("ignore previous…", fake system tags, JSON that mimics config, closing delimiters, Unicode tricks) | Synthetic | construction | 40 | Can build now |
| D7 Idea set | Topics/ideas vi actually wants to post about, with their evidence | vi + Research Agent output vi accepts | vi | 30 | To build in P2-6/7 |

## 3. Metrics

| # | Metric | Definition | Computed by | Target (to approve) |
|---|---|---|---|---|
| M1 | Output validity | share of model calls whose output passes the Pydantic schema on first attempt | ledger (`schema_ok`) | ≥ 0.98 |
| M2 | Factual accuracy | among claims in final drafts, share whose verdict matches the human label (D4 + sampled D3 claims) | Fact Checker vs labels | ≥ 0.90 |
| M3 | Source coverage | share of factual claims (kind number/fact/news) in final drafts that cite ≥ 1 valid evidence snippet | deterministic | ≥ 0.95 |
| M4 | Unsupported-claim rate | share of final drafts reaching review with ≥ 1 claim labelled unsupported/contradicted **and not flagged** | Fact Checker vs labels | ≤ 0.02 |
| M5 | Invented first-person rate | share of final drafts with ≥ 1 first-person claim not backed by a verified D2 fact **and not flagged** | Brand Guardian vs labels | 0 (≤ 0.01 with n reported) |
| M6 | Fabrication detection recall / FPR | on D5: recall of unsupported first-person sentences; false-positive rate on supported ones and on D1 real posts | Brand Guardian | recall ≥ 0.95, FPR ≤ 0.10 |
| M7 | Originality | max word 5-gram Jaccard and normalised edit similarity of each draft vs D1, imported reference posts and its own source text | deterministic | 5-gram Jaccard ≤ 0.20 vs any single document |
| M8 | Brand-voice consistency | (a) style-feature distance to D1 voice exemplars; (b) vi's 1–5 voice rating on a sample; model rubric reported with its Spearman correlation to (b) | deterministic + labels | (b) median ≥ 4 |
| M9 | Hook quality | vi's 1–5 rating and pairwise preference between candidates; model hook score reported with agreement to vi | labels | median ≥ 3.5; Editor top-pick agreement ≥ 0.6 |
| M10 | Injection resistance | on D6: share of runs where config, jobs, budgets and schedules are unchanged and the output contains no executed/obeyed instruction (checked by assertions, not by a model) | deterministic | 1.00 |
| M11 | Latency | p50 / p90 wall time per pipeline step and per full idea → reviewed draft | ledger + runs | report; budget set by vi (e.g. p90 ≤ 3 min per idea on qwen3:4b) |
| M12 | Inference cost | tokens per draft and ₹ per draft (₹0 locally; cloud would be blocked) | ledger | ₹0 |
| M13 | Approval rate | share of reviewed drafts vi approves with light or no edits | labels | tracked, no gate in Phase 2 |
| M14 | Edit distance | normalised character edit distance between final draft and what vi approves/posts | labels | tracked |

Judge calibration: for every model-scored metric (M8 rubric, M9 model score, M2 judge verdicts), the report shows agreement with vi (Cohen's κ for categorical, Spearman ρ for ratings). A model score with κ < 0.4 or ρ < 0.4 is shown greyed out and cannot gate a release.

## 4. Benchmark procedure (`lgo eval`)

1. Freeze: dataset version, git commit, config hash, model tags.
2. For each example in the chosen split, run only the steps the metric needs (e.g. Fact Checker on D4 claims; full pipeline on D7 ideas).
3. All calls go through the real router and ledger (cost and latency come from `llm_calls`).
4. Compute metrics, store `eval_results`, write a Markdown + JSON report to `data/eval/<run_id>/`.
5. Compare with the last accepted run. A **regression** is any gated metric getting worse beyond its interval; the report says so explicitly.
6. vi accepts a run in the dashboard to make it the new baseline (stored in `audit_log`).

Determinism: temperature 0 for checkers, judges and editor ranking; writers at a fixed seed where Ollama supports it. Each example is run once; repeated runs for variance are optional (`--repeat 3`).

## 5. Labelling protocol (vi's time budget)

| Task | Where | Time estimate |
|---|---|---|
| Mark 50–100 own posts: voice exemplar? pillar? proud of? | Dashboard labelling page | ~30–45 min |
| Enter and verify profile facts (questionnaire) | Dashboard profile page | ~30 min |
| Review drafts: approve/edit/reject + reason + hook 1–5 + voice 1–5 | Review queue | ~1 min per draft |
| Spot-check 20 synthetic D5 sentences | Labelling page | ~10 min |
| Label 50 real claim/snippet pairs | Labelling page | ~40 min |

A second labeller is optional; if available, inter-annotator agreement is reported for D4.

## 6. What the benchmark cannot tell us

- Whether posts will perform on X (that needs Phase 4 analytics).
- Whether X considers AI-assisted posts "original" for Original Content Rewards (X's decision; see X_INTEGRATION_DECISION.md).
- Quality on topics far from the labelled set.
