# Open Questions

Last updated: 2026-12-01 (Phase 1 reconcile). No question has been deleted. Answered ones are kept with their answer so the history stays visible. Decisions live in IMPLEMENTATION_DECISIONS.md.

Labels: **ANSWERED** (vi decided), **PARTIAL**, **OPEN** (needs vi), **TECHNICAL** (settled during implementation).

## 1. Questions for vi

| # | Question | Status | Answer / current default |
|---|---|---|---|
| Q1 | Which account does `agent17_history.json` belong to, and is agent17 still running anywhere vi controls? | **PARTIAL** | Identity: **UNKNOWN** (D3). On 2026-12-01 no Python process, agent launcher or matching scheduled task was running on LAPTOP-CFCMSKJN. Other machines unchecked |
| Q2 | Can vi provide Lokesh's last 100–300 posts (X archive `tweets.js` or pasted)? | **OPEN** | Strategy for `your_handle` stays hypothetical until then |
| Q3 | Can vi export X analytics (CSV) for the last 90 days? | **OPEN** | No performance claims |
| Q4 | Who is Lokesh for this account: stack, projects, work/studies, city, opinions, off-limits topics? | **PARTIAL** | Positioning set to hybrid business/AI/technology/building (D4). Concrete real-life details still needed; nothing is invented meanwhile |
| Q5 | Language: English only, or Hinglish/Hindi too? | **ANSWERED** | English (D5) |
| Q6 | Which API keys exist, and what monthly budget per provider? | **ANSWERED (budget)** | Additional API budget ₹0 (D8). Cloud providers disabled. Which keys exist is irrelevant until the budget changes |
| Q7 | Approve the stack | **ANSWERED** | Approved with additions: uv, HTTPX, Ruff, Pyright, pre-commit (D12–D16) |
| Q8 | Operating rule: "AI suggests, researches and checks; the idea and final wording are Lokesh's"? | **ANSWERED 2026-12-01** | **No.** vi chose automatic publishing through the official X API only, with the owner's recorded consent and the conditions in IMPLEMENTATION_DECISIONS §2. Not built yet (milestone 10) |
| Q9 | Approve the excluded list (no likes, follows, DMs, automated replies, browser automation, autonomous publishing) | **ANSWERED 2026-12-01** | Still excluded: likes, aggressive follows, unsolicited replies, bulk DMs, engagement manipulation, browser automation, AI auto-replies without X's written approval. Autonomous **publishing via the official API** is now allowed (Q8) |
| Q10 | Drop politics/news-account QTs, motivation one-liners and unverified "fun facts" from the mix? | **OPEN** | Default: dropped. Not used by Phase 1 code |
| Q11 | Where should the code live? | **ANSWERED** | Private GitHub repo `lokesh-growth-os` (D7) |
| Q12 | Is ~10 drafts/day in the review queue realistic? | **OPEN** | No daily quota exists (D6). Queue size becomes a configurable cap; default to be set with vi in Phase 2 |
| Q13 | Approve a future Web Intent "open compose" helper (no credentials)? | **OPEN (new)** | Not before Phase 3. See X_INTEGRATION_DECISION §5 |
| Q15 | X API budget for automatic publishing (posting is paid per request; ₹0 covers cloud AI only) | **OPEN (new)** | Needed before milestone 10. No X API spend until approved |
| Q16 | Is vi the owner of `@your_handle`, or acting for Lokesh? Who gives the recorded consent for automated posting, and who creates the X developer app? | **OPEN (new)** | Consent must come from the account owner |
| Q17 | Posting limits and time windows for automatic publishing (e.g. max posts/day, quiet hours, spacing) | **OPEN (new)** | Conservative default proposed at milestone 8; no catch-up bursts after downtime |
| Q18 | How should critical errors reach the owner (Windows notification, email, other)? | **OPEN (new)** | Needed for milestone 9; sending email would need its own approval |
| Q14 | Should the legacy copies on the laptop (`Desktop\twitter-growth-agents-share`, `Downloads\twitter-growth-agents-share`, both with `browser_profile`, and the 501 MB zip) be deleted or moved? | **OPEN (new)** | vi's action. LGO never reads them |

## 2. Hardware (now verified)

| Item | Answer |
|---|---|
| OS | Windows 11 Home 10.0.26200 x64 |
| CPU | i7-13700HX, 16 cores / 24 threads |
| RAM | 15.7 GB |
| GPU | RTX 3050 6GB Laptop GPU, driver 610.91 |
| Free disk | C: 67.1 GB, D: 46.8 GB |
| Laptop stays on and plugged in during work hours? | **OPEN.** Phase 1 does not depend on it: the worker only runs when vi starts it |

## 3. Technical questions settled during implementation

| Question | Status |
|---|---|
| Does X's compose intent accept prefilled text? | Verified in docs 2026-12-01: `https://x.com/intent/tweet?text=` (X_INTEGRATION_DECISION §1). Not built in Phase 1 |
| Analytics export format | Phase 4 |
| Encryption at rest (SQLCipher vs OS disk encryption) | **OPEN.** Phase 1 default: OS disk encryption (BitLocker/Device Encryption) if enabled; DB in `data/`, gitignored |
| Public source allowlist for trend discovery | Phase 5 |
| Which Ollama models fit 6 GB VRAM with acceptable JSON reliability | Phase 1 benchmark |
