# Content performance

Status: **No data.** Last updated 2026-12-01.

No performance claims are made anywhere in this system until real numbers exist. Topic, format and timing choices are hypotheses until then.

## Authorised data sources (in order of preference)
1. X analytics CSV export downloaded by Lokesh (Analytics → export), dropped into `analytics/imports/`.
2. X data archive (`tweets.js`) for post history and timestamps.
3. Numbers Lokesh pastes by hand.

Not used: scraping x.com, logged-in browser sessions, third-party mirrors, the X API (₹0 budget; see X_INTEGRATION_DECISION.md).

## What each run will compute once data exists
Per category, hook type and time slot: number of posts (n), median impressions, median engagement rate, profile visits and follows per post. No conclusion is drawn for any group with n < 15.

## Experiments queued (from CONTENT_STRATEGY §3.5)
| Experiment | Arms | Status |
|---|---|---|
| Question vs statement, same topic | 2 | Not started |
| Morning (08–11 IST) vs evening (19–22 IST) | 2 | Not started |
| Sourced data post vs opinion post | 2 | Not started (new, suggested by this trial) |

## Log
| Date | Posts confirmed published | Data imported | Notes |
|---|---|---|---|
| 2026-12-01 | 0 | none | Trial run only |
