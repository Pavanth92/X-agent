# Creative production and learning validation (Phase 2.5)

## Evidence levels

| Stored | Shown | Allows |
|---|---|---|
| headline | headline only | single post, news update, discussion; no explainers, no visuals |
| summary | abstract or summary only | also threads, graphics, carousels, short videos |
| article | full article or document | also paper breakdown, tutorial, analysis, tool review, explainer, demo and screen-recording video |

arXiv `/abs/` pages are abstracts, never full articles, and are no longer fetched when the feed
already gives the abstract. Prompts state the level, and wording that claims the whole paper
was read fails the fact check. arXiv papers are ranked against active niches (topics, keywords,
excluded topics) before the first 10 are kept; feed order only breaks ties.

## From opportunity to package

1. The planner picks a format; rules overrule what the evidence cannot carry. Visuals are optional.
2. For a visual, carousel or video the local model writes a structured brief. Facts, data points,
   quotations, slides and scenes are checked against the source without a model; then a separate
   model pass re-checks every line shown or spoken. One retry, then the package stays a text post.
3. The image prompt is built from the verified brief and `config/creative.yaml` (visual direction).
4. Manual transfer: copy the prompt into the Gemini app or another tool, upload the result.
5. Each upload is a new version with type, size in pixels, provider, tool, prompt and sha256.
   Automatic checks cover readability of the file, size, shape, type and alt text only.
6. A person approves every visual: eight questions plus typing the words seen, which are checked
   against the source. Only then is the package ready. Older versions are kept as "replaced".
7. Publishing stays manual on X; the link and numbers are entered by hand.

No image API is connected. `kind: api` providers are refused while enabled (budget ₹0). A consumer
Gemini subscription is treated as manual.

## Learning

Editorial (review decisions), audience (replies, reposts, bookmarks, profile visits, follows per
impression) and commercial (link clicks, conversions, revenue) are separate estimates. Likes and
impressions are never scored. Ranks limit outliers; missing numbers are skipped. Audience counts
from 5 measured posts (up to 50% at 15), commercial from 8 (up to 20%). A winner needs 12 measured
posts in two groups and 95% probability, stricter with more groups.

`strategy_evaluations` records, per version: changes, reasons, evidence, expected and observed
outcome, reviews, published and measured posts, conclusion. "improved" needs 12 measured posts in
both versions; otherwise the page says learning is limited to editorial feedback. Differences over
time are observations, not controlled tests.

## Migration 0006

`creative_assets` (type, slot, version, size, status, checks, review), `content_packages`
(evidence_level, new formats), new brief kinds, `strategy_evaluations`; arXiv rows counted as
articles become summaries. Downgrade is destructive for this data.
