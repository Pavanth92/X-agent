# Phase 2 Data Requirements

Status: **PROPOSAL.** Date: 2026-12-01.

The system has **no** data about Lokesh today. It has not read his X profile (no login, no scraping), and it will not invent posts, opinions, achievements or biography. Everything below must come from vi or from public, allowlisted sources vi approves.

## 1. Missing data from vi (blocking)

| # | Data | Why it is needed | Format | Blocks | Minimum |
|---|---|---|---|---|---|
| R1 | Lokesh's own past posts | Voice exemplars (D1), originality baseline (M7), first-person false-positive test (M6) | X data archive (`data/tweets.js` from Settings → Your account → Download an archive) **or** posts pasted into the dashboard, one per entry, with date | Brand Guardian voice stage, Evaluator D1 | 50 posts; 100–300 preferred |
| R2 | Verified profile facts | The only allowed basis for first-person statements | Questionnaire in the dashboard: each fact is one sentence + kind (project, role, skill/tool, education, location, opinion, preference, off-limits) + "OK to mention publicly?" + vi's verification | Brand Guardian, Strategist personal angles | 20 facts |
| R3 | Off-limits topics and phrases | Brand rules | List in the dashboard | Brand Guardian | Any (can be empty) |
| R4 | Topics Lokesh wants to talk about (now) | Idea set D7, source selection | 10–30 short lines | Research Agent focus, Evaluator D7 | 10 |
| R5 | Source allowlist | Research Agent may only fetch these | Up to ~15 entries: RSS/Atom feed URLs, GitHub repos to watch, arXiv categories, whether Hacker News is in | Research Agent | 3 sources |

## 2. Data that accumulates during Phase 2 (vi's time)

| # | Data | How | Volume |
|---|---|---|---|
| R6 | Draft decisions with reasons and ratings (D3) | Review queue | 60–100 over the phase |
| R7 | Labels on real claim/snippet pairs (D4) | Labelling page | 50 |
| R8 | Spot-check of synthetic fabricated-claim sentences (D5) | Labelling page | 20 |
| R9 | Reference posts vi chooses to paste (e.g. from `your_handle`) for originality checks only | Paste into dashboard, tagged `reference` | Optional; never used as voice examples |

## 3. Data the system will not use

| Not used | Reason |
|---|---|
| Lokesh's X profile, timeline, followers or analytics fetched from X | No X access (no login, no scraping, no paid API at ₹0) |
| Any data from the legacy project or its `browser_profile` | Untrusted, account-risk material |
| `agent17_history.json` posts as Lokesh's voice | Account identity UNKNOWN; content included fabricated facts |
| Generated "example posts" presented as Lokesh's | Would be invented history |
| Private messages, emails, contacts | Not needed; privacy |

## 4. Storage and privacy

- All imported data lives in `data/lgo.db` on the laptop, never in Git.
- `profile_facts` marked "not OK to mention publicly" are used only for checking (to catch contradictions), never placed in a draft prompt.
- Every imported record keeps `origin` (archive / pasted / approved / synthetic), `imported_at` and the file hash it came from.
- Deleting a fact or post in the dashboard deletes it from the DB (with an `audit_log` entry); evaluation reports that used it keep only its id.

## 5. What Phase 2 can do before R1/R2 arrive

- Build migrations, scheduler, safe fetch client, Fact Checker and the injection corpus (none need Lokesh's data).
- The Brand Guardian deterministic stage works without R2, but in "strict" mode: every first-person claim fails until facts exist.
- No voice tuning, no D1-based metrics, and no drafting with personal angles until R1/R2 exist. Drafts would be impersonal explainers/questions only.
