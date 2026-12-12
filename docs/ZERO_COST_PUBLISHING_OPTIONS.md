# Zero-Cost Publishing Options (investigation)

Date: 2026-12-01. Status: **for vi's decision; nothing implemented.** Checked against X's documentation and developer forum (sources at the end). X changes pricing often, so recheck the Developer Console and help pages before implementing anything.

Constraint from vi: no browser scripting, no cookie manipulation, no restriction circumvention. Daily target: up to 13 quality-gated original posts.

## 1. Findings

| Question | Finding | Confidence |
|---|---|---|
| Is there still a free X API tier with write access? | **Apparently not for new developers.** The current platform is pay-per-use with credits bought upfront. A February 2026 developer-forum post says the legacy Free, Basic and Pro packages are deprecated, and users asking to "downgrade to free" were pointed to pay-per-use. Older pages that mention a free write allowance (500 or 1,500 posts per month; they disagree) predate the change | Medium: confirm in the Developer Console when the owner creates the app |
| Price of posting through the API | $0.015 per post; **$0.20 per post that contains a URL** (changelog, effective 2026-04-20). Summoned replies $0.01 | High (official changelog) |
| Any free credit? | New pay-per-use accounts can receive **up to $70** in credits (official changelog wording: "up to"). Not guaranteed | Medium |
| Does X's Web Intent cost anything? | No. It opens X's own compose box with the text filled in; it needs no app, no credentials and no API calls | High (official docs) |
| Can posts be scheduled inside X itself? | Yes, through X's own tools: X Pro (formerly TweetDeck) and Media Studio support scheduling; X Ads composer can schedule organic posts. Whether a paid X Premium subscription is required for X Pro on this account must be checked; longer posts need Premium | Medium |
| Effect on Original Content Rewards (OCR) | OCR terms say content "created or posted using automated means" is ineligible. Fully automatic API posting very likely makes those posts ineligible for OCR payouts. Human-posted options keep the question open | High that automated posting is excluded; eligibility of AI-assisted, human-posted content is X's call |

## 2. Options

| # | Option | Cost | Owner effort | Fully automatic? | Compliance | Notes |
|---|---|---|---|---|---|---|
| A | **Official API, pay-per-use**, text-only posts (no links) | 13/day × 30 × $0.015 ≈ **$5.85/month** (any free credit is used first) | One-time app setup and consent | **Yes** | Compliant (official API) | Needs an X API budget approval (OPEN_QUESTIONS Q15). Avoid URLs in posts ($0.20 each) or put links in a later manual reply. Very likely OCR-ineligible |
| B | **One-tap Web Intent**: the dashboard (or a daily report link) opens each approved post in X's compose box; the owner taps Post | ₹0 | ~13 taps a day, can be done in one 5-minute batch or from a phone | No | Compliant (documented web feature, human presses Post) | Keeps a human in the loop; the system logs the post after the owner pastes the URL or confirms |
| C | **Batch scheduling in X's own tools** (X Pro / Media Studio): the system prepares the day's 13 posts with suggested times; the owner schedules them in one sitting | ₹0 (if X Pro is available without Premium on this account) | ~10 minutes a day | No | Compliant | Spreads posts through the day without the laptop being on; posting happens on X's side |
| D | Free API tier | — | — | — | — | Not available to new developers per current information |
| ✗ | Browser automation, cookie/session reuse, unofficial or reverse-engineered APIs, third-party tools that log in as the user | — | — | — | **Excluded** | Violates X's rules and vi's constraints |

## 3. Recommendation

1. **Now (₹0):** build the publishing queue so it supports **Option B** first (one-tap intent from the dashboard, plus a daily "ready to post" list). It works the day drafting works, costs nothing and needs no credentials.
2. **When vi approves a small X API budget:** add **Option A** as the automatic path behind the same queue (rate limits, duplicate checks, kill switch, consent record). At 13 text-only posts a day the cost is about $6/month.
3. Option C is a good manual alternative to B if the owner prefers to schedule once a day; it needs a check of X Pro access on the account.

Decision needed from vi: B now and A later (recommended), or A only (needs budget), or C.

## 4. Sources

- X API pricing: https://docs.x.com/x-api/getting-started/pricing
- X API changelog (post price $0.015, URL posts $0.20, free credits): https://docs.x.com/changelog
- Usage and billing: https://docs.x.com/x-api/fundamentals/post-cap
- Forum, "No free plan?": https://devcommunity.x.com/t/no-free-plan/257026
- Forum, downgrade to free tier request: https://devcommunity.x.com/t/request-to-downgrade-from-pay-per-use-to-free-tier-for-light-posting-automation/258124
- Web Intent: https://docs.x.com/x-for-websites/post-button/guides/web-intent
- X Pro: https://help.x.com/en/using-x/x-pro and https://help.x.com/en/using-x/advanced-postdeck-features
- Scheduled posts (X Ads / Media Studio): https://help.x.com/en/business-and-advertising/scheduled-tweets
- Original Content Rewards: https://help.x.com/en/using-x/original-content-rewards

These were read through search summaries of the official pages, not a manual read of every page.
