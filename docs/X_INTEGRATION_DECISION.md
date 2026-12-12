# X Integration Decision Record

Status: **DECIDED 2026-12-01 by vi: automatic publishing through the official X API only** (details and conditions in IMPLEMENTATION_DECISIONS §2). Not implemented yet. Before implementation (milestone 10): re-verify every row below, get an **X API budget** approved (posting is paid; the ₹0 budget is for cloud AI only), and record the account owner's explicit consent. Everything in §3 marked prohibited stays permanently excluded, and AI-powered automated replies stay out unless X gives prior written approval.

Original assessment (2026-12-01) follows.
Reviewed: 2026-12-01, against X's official documentation listed in §6. X changes its API pricing and rules often (the posting price changed on 2026-04-20). Re-verify every row before acting on it.

Phase 1 implements **no** X integration of any kind (see IMPLEMENTATION_DECISIONS.md §2).

## 1. Officially supported integration routes

| Route | What it is | Needs credentials in LGO? | Notes |
|---|---|---|---|
| Manual posting in X's own app or website | Lokesh copies text and posts | No | Zero platform risk from tooling |
| **Web Intent** (`https://x.com/intent/tweet?text=…`) | Opens X's compose screen in the user's own browser with text pre-filled; the user edits and presses Post | No. X's docs say web intents need no X app, no stored app credentials and no permission prompt | Text is pre-selected and editable; total length must fit 280 characters or the user must edit before posting. Cannot be loaded in an iframe |
| **X API v2** (official) | Programmatic reads and writes with OAuth through a developer app | Yes (OAuth tokens) | Pay-per-use credits; Basic/Pro plans still exist for legacy subscribers |
| **X data archive** download and analytics export | Files the account owner downloads from X settings | No | Already the planned input for Phase 4 analytics |
| Scripting x.com in a browser (Playwright, Selenium, cookie reuse) | Not an official integration | — | X's Automation rules treat non-API automation of the website as a suspension risk. **Never.** |

## 2. Actions allowed by current X documentation

Per the Automation rules and Developer Guidelines (help.x.com, docs.x.com, read 2026-12-01):

- Automated or scheduled **posting** through the API is permitted for informational, entertainment or novelty content, as long as the other rules are followed.
- **Replies/mentions** by automation are allowed only in response to a user's own interaction, one automated reply per interaction. Following an account is not sufficient intent. The changelog says programmatic replies are now only allowed when the original post's author "summoned" the replier.
- **Reading your own data** (own posts, mentions, followers) through the API is allowed and billed as "Owned Reads".
- Composing via **Web Intent** is a supported public feature.

## 3. Actions that carry policy or account risk

| Action | Status per X docs | Risk for `your_handle` |
|---|---|---|
| Automated likes | Prohibited (Automation rules; Developer Guidelines prohibit auto-liking by keyword, hashtag, user or schedule). Like endpoint removed from self-serve tiers | Suspension |
| Automated follow / unfollow | Prohibited; follow endpoints removed from self-serve tiers | Suspension |
| Unsolicited automated replies or mentions | Prohibited | Suspension, spam labels |
| Bulk or unsolicited DMs | Prohibited | Suspension |
| Scripting the X website | Non-API automation may result in permanent suspension | Highest risk; this is what the legacy fleet did |
| Automated quote posts | Quote-post writes removed from self-serve tiers | Not available legitimately on self-serve |
| AI reply bots | Sources conflict: an older help page requires X's prior written approval; newer Developer Guidelines say none is needed if rules are followed | Treat as needing approval; out of scope |
| Autonomous publishing of content intended for **Original Content Rewards** | OCR terms: content "created or posted using automated means" is ineligible; bots inflating engagement can lead to withheld or adjusted payments | Loss of OCR eligibility even if the account survives |
| Any automated engagement exchange, pods, reciprocal schemes | Prohibited (platform manipulation) | Suspension |

## 4. Capabilities that require paid API access

All X API writes and reads are billed in pay-per-use credits bought upfront (no subscription, no minimum). New accounts may receive up to $70 of free credits. Rates as published (USD, re-verify in the Developer Console):

| Capability | Price per X docs | Within ₹0 budget? |
|---|---|---|
| Create a post | $0.015 per post (from 2026-04-20) | No |
| Create a post containing a URL | $0.20 per post | No |
| Summoned reply | $0.01 | No |
| Read own posts/mentions/followers (Owned Reads) | $0.001 per resource | No (cheap, but not zero) |
| Read other users' posts | $0.005 per post; user lookups $0.010 | No |
| Likes, follows, quote-post writes | Removed from self-serve tiers | Not available |

Developers have reported undocumented double charges for media posts and $0.20 URL-rate charges on plain posts (community forum, unconfirmed). Any API plan must include ledger reconciliation against the Developer Console.

**Implication with the ₹0 budget:** every API capability is out of scope. Web Intent and manual posting cost nothing.

## 5. Capabilities that would need separate explicit approval from vi

Each of these needs its own written decision, a security review and an update to SECURITY_REVIEW.md before any code is written:

1. A "publishing helper" that opens a Web Intent in vi's browser (no credentials; lowest risk). *Candidate for Phase 3.*
2. Storing any X OAuth token in LGO, even read-only.
3. Reading own posts or metrics through the X API (paid Owned Reads) instead of the free archive/CSV export.
4. Posting through the X API, scheduled or immediate, with or without a human click per post.
5. Any reply capability beyond drafting suggestions that Lokesh sends by hand.
6. Spending any API money (requires raising D8 from ₹0).

Permanently excluded regardless of approval, because X's rules prohibit them: automated likes, follows/unfollows, unsolicited replies, bulk DMs, browser scripting of x.com, cookie or browser-profile reuse, engagement manipulation, rate-limit evasion.

## 6. Sources (official, read 2026-12-01)

- Automation rules: https://help.x.com/en/rules-and-policies/x-automation
- Developer Guidelines: https://docs.x.com/developer-guidelines
- Developer Policy: https://docs.x.com/developer-terms/policy
- X API pricing: https://docs.x.com/x-api/getting-started/pricing
- X API changelog: https://docs.x.com/changelog
- Usage and billing: https://docs.x.com/x-api/fundamentals/post-cap
- Web Intent: https://docs.x.com/x-for-websites/post-button/guides/web-intent
- Original Content Rewards: https://help.x.com/en/using-x/original-content-rewards
- Original Content Rewards terms: https://legal.x.com/en/original-content-rewards-terms

These were read through search summaries of the official pages, not a full manual read of every page. Before Phase 3, re-read the Automation rules and OCR terms in full.
