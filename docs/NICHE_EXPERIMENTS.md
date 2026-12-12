# Niches and Experiments (Phase 2.2)

## What it is

Niches are experimental positioning profiles for @your_handle. Each run of the content pipeline works for one niche (or, in an experiment, takes turns across several), and every topic, idea and draft records its `niche_id` and `experiment_id`. Nothing is posted automatically; approval stays human, and published numbers are typed in by hand.

## How to use it

1. **Start the dashboard:** `uv run lgo serve`, open http://127.0.0.1:8765/.
2. **Niches** (top menu): four experimental niches are pre-created. Click a name to edit description, audience, core topics, keywords, tone, preferred formats, excluded topics, approved sources (keys from `config/sources.yaml`; empty = all) and extra instructions. **Pause** stops new drafts, **Resume** restarts, **Archive** retires the niche but keeps its history. **Create a niche** at the bottom of the page.
3. **One niche:** press **Queue run** next to it, then on the Dashboard press **Run next job now**.
4. **Experiments:** name it, tick two or more active niches, choose review-ready drafts per niche and the date range, then **Create experiment**. Press **Queue run** (then **Run next job now**) as often as you like: each run takes turns between the niches until every niche has reached its quota. **Pause**, **Resume** or **Complete** at any time.
5. **Review:** each card shows its niche (and "experiment"). Approve or reject as before.
6. **Performance:** after you post an approved draft yourself, open **Performance**, paste the post link (or id), the time you posted (IST), and whatever numbers X shows you. Leave unknown fields blank. Later, add a newer snapshot with updated numbers.
7. **Results:** compare niches. Filter by dates (when drafts were generated, IST), niche, format and experiment.

## How the numbers are calculated

| Metric | Formula | Shown only when |
|---|---|---|
| Engagement rate | (likes + replies + reposts + bookmarks) ÷ impressions | all five numbers entered, impressions > 0 |
| Reply / repost / bookmark rate | that count ÷ impressions | both entered, impressions > 0 |
| Profile-visit rate | profile visits ÷ impressions | both entered |
| Follows per 1,000 impressions | follows ÷ impressions × 1,000 | both entered |

Blank fields are stored as "unknown" (NULL), never as 0. Averages and medians use only posts where that metric exists, and the results table prints `n` for every figure. The most recent snapshot of each post is used. A niche with fewer than 10 published posts is labelled **preliminary**, and no niche is ever declared a winner: results are descriptive, not statistical tests.

## Safety unchanged

Niche instructions are added below the hard rules and say they cannot override them: no first-person claims, facts only from the source with verbatim quotes, no invented numbers, no engagement bait. Each model request contains exactly one niche profile (tested). Niche and experiment settings can only be changed from the CSRF-protected dashboard; model output cannot change them. The ₹0 cloud gate, the usage ledger, the 13-a-day limit and the 26-draft review backlog pause all still apply across niches.

## Database (migration 0003)

New tables: `niches`, `experiments`, `experiment_niches`, `post_metrics`. New nullable columns `niche_id`, `experiment_id` on `topics`, `ideas`, `drafts` (older drafts show as "General (no niche)"). Downgrade is destructive (deletes niches, experiments and entered metrics) and is documented in the migration. The live database was backed up to `..\lgo-backups\lgo-pre-0003-20261201.db` before upgrading.

## First live pilot (2026-12-01)

Experiment "Pilot: AI & Tech vs Business × Tech", 2 review-ready drafts per niche. One run on qwen3:4b (49 s, ₹0): 2 topics, 10 candidates, 4 selected (2 per niche), 6 rejected by the checks.

## Known limitations

1. **Small samples.** Results are descriptive only; nothing tells you which niche is better until each has many published posts with numbers.
2. **The 13-a-day cap is global.** A 4-niche × 5-draft experiment needs at least two days.
3. **Topic matching is by source only.** A niche limited to a source with no fresh items produces nothing; there is no keyword pre-filter yet beyond the model's topic choice.
4. **Same model writes and judges**, and judge "relevance" is now niche-relative but uncalibrated.
5. **Manual metrics only.** No X API import (by design at ₹0). Numbers are as accurate as what is typed in; the post link is validated in form only and never fetched.
6. **Exposure differences are not normalised.** Rates are per impression, but posts with very different reach are averaged together; the table shows medians and n to make this visible.
7. **Format filter** relies on the format the writer reported for each candidate.
8. Seven general (pre-niche) drafts were approved in the dashboard before this milestone; they appear under "General (no niche)".
