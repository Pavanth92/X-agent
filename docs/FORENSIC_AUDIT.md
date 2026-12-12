# Forensic Audit: twitter-growth-agents-share

Audit date: 2026-12-01. Auditor: Claude (read-only static review).
Method: every Python, HTML, batch, JSON, Markdown and PDF file in both packages was read or structurally parsed. Nothing was executed. No browser was opened against X and no login was attempted. The update zip was extracted into a fresh, empty directory. The browser profile was inspected only by listing files and counting hostnames in one cache index file (see SECURITY_REVIEW.md).

---

## 1. What was actually supplied

There are two packages, and the zip is **not** a newer version of the same files. No file name appears in both. They are two different generations of the same author's agent fleet, sharing a set of helper modules that were not supplied in either package.

| Package | Location | Files | Lines of Python |
|---|---|---|---|
| A. "share" folder | `twitter-growth-agents-share/` | `agent7_verified_followers_engager.py` (539), `agent17_verified_impression_machine.py` (1,718), `agent18_homefeed_verified_blaster.py` (707), `agent22_bangalore_intern.py` (1,360), `HOW_TO_USE.pdf` (4 pages), `agent17_history.json` (1.3 MB), `browser_profile/` (Chromium profile, ~207 MB, 994 files in the copy) | 4,324 |
| B. Update zip, dated 2026-11-14/15 | `x-agents-update-2026-11-15.zip` | `agent28_follow_post_engage.py` (1,136), `agent29_simple_poster.py` (1,145), `agent30_dm_support.py` (1,098), `agent31_unfollow_cleaner.py` (265), `agent32_supervisor.py` (923), `agent33_dashboard.py` (378) + `.html` (614), `x_mailer.py` (116), `x_reply_budget.py` (162), 3 `.bat` launchers, `README.md`, `agent32_control.example.json` | 5,223 |

### 1.1 Modules referenced but missing from both packages

Both packages import modules that are not present. Neither package runs as supplied, and the most important logic (LLM routing, browser primitives, state) cannot be audited directly. Their behaviour below is inferred from call sites only.

| Missing module | Used by | Role (inferred) |
|---|---|---|
| `llm_router.py` | 17, 18, 22, 28, 29, 30, 33 | Multi-provider chat completion; `chat(messages, max_tokens, temperature, prefer=[...], effort=...)` |
| `groq_client.py` | 7 | Older direct Groq client (`generate_reply`) |
| `browser_utils.py`, `x_testid_shim.js` | all browser agents | Playwright wrapper, `human_pause`, `human_type`, `human_scroll`, `safe_click`, compose helpers |
| `config.py` | 7, 17, 18, 22 | `TECH_POST_SEEDS`, `TECH_POST_EXAMPLES`, `TECH_POST_FALLBACKS`, `NICHE_SEARCH_TERMS`, `append_relevant_hashtags()` |
| `state_store.py` | 7, 17, 18 | Shared `state.json` key/value store |
| `login_check.py`, `login_setup.py` | 7, 18, 22 | Session check and manual login bootstrap |
| `posting_schedule.py` | 17, 22 | `gap_after_post()` |
| `free_image_gen.py`, `pexels_media.py` | 17, 22 | Image generation and stock media |
| `vht20k_sprint.py`, `vht_content.py` | 28, 29 | History, `_is_too_similar`, `_already_seen`, `_sanitize`, `FACT_SEEDS` |
| `agent29_brain.py`, `agent29_quotes.py`, `agent29_imgpuzzle.py`, `agent29_communities.py` | 29 | Mode weighting learned from views, quote posts, image puzzles, community posting |
| `start_agent28.bat` … `start_agent31.bat`, `requirements.txt`, `.env.example`, `0_install.bat`, `1_login_first.bat` | launchers | Not supplied |

**Consequence:** the migration cannot "lift" any agent. Anything retained must be re-implemented from the patterns documented here.

---

## 2. Architecture as built

```mermaid
flowchart LR
  subgraph Win["Windows laptop (always on, lid-close disabled)"]
    BAT[".bat launchers<br/>infinite restart loops"] --> A29 & A28 & A30 & A31 & A32 & A33
    A29["agent29 poster"] -->|Playwright| P1[(browser_profile)]
    A28["agent28 follow/reply/like"] -->|Playwright| P2[(browser_profile_engage)]
    A30["agent30 DMs + likes"] -->|Playwright| P3[(browser_profile_dm)]
    A31["agent31 unfollow"] -->|Playwright| P4[(browser_profile_unfollow)]
    A29 -->|writes| CK[x_session_cookies.json]
    CK -->|add_cookies| P2 & P3 & P4
    A32["agent32 supervisor"] -->|taskkill / start| A29 & A28 & A30 & A31
    A32 --> CTL[agent32_control.json]
    CTL --> XRB[x_reply_budget.py] --> A28 & A29 & A30
    A33["agent33 dashboard :8765"] -->|LLM 'ACTION' lines| A32
    A32 --> MAIL[x_mailer → Gmail SMTP]
  end
  A29 & A28 & A30 & A33 --> LLM["llm_router (missing)<br/>Groq / Gemini / Cerebras / OpenRouter"]
  P1 & P2 & P3 & P4 --> X(("x.com web UI"))
```

Package A is the same shape with agents 7, 17, 18 and 22 sharing one `browser_profile`.

Key properties:
- **No X API is used anywhere.** Every action is DOM scripting of x.com through Playwright with "human-like" pauses and typing.
- **Coordination is through files**: JSON state per agent, a shared `posted_tweets.txt`, timestamp text files for budgets, a control JSON written by the supervisor, and log lines parsed with regexes.
- **The operating account is hard-coded as `your_handle`** in `agent28` (`A28_HANDLE` default), `agent30` (`OWN_HANDLE`), `agent31` (`OWN`) and in the dashboard's LLM system prompt. Package B is the automation that runs the reference account.

---

## 3. Agent inventory

| Agent | Package | What it does | X rule status (see §9) |
|---|---|---|---|
| agent7 Verified Followers Engager | A | Walks your verified followers, opens each one's latest post, posts an LLM reply | Unsolicited automated replies, non-API scripting |
| agent17 Verified Impression Machine | A | 3 phases looping forever: timeline likes + replies, burst of 20 original posts, 10 quote posts of "mega" accounts; likes its own posts right after posting ("velocity boost") | Automated likes, unsolicited replies, bulk quotes, self-engagement manipulation |
| agent18 Home-feed Verified Reply Blaster | A | Scans up to 4,000 home-feed posts, replies to verified authors only, up to 500 replies per run, 8–40 s apart | Unsolicited automated replies at volume |
| agent22 Bangalore Intern | A | Fictional "21-year-old intern" persona: slot posts (gm/chai/lunch), AI photos from pollinations.ai, quote/reply rounds, follow-from-search (default 120/day) | Inauthentic persona, automated follows, replies, quotes |
| agent28 Follow/Post/Engage | B | Follows from verified accounts' follower lists (cap 400/day), follow-back, unfollow cleanup (150/day), likes+replies to own verified followers, reply-backs, "big account" early replies, scans viral formats, scrapes analytics responses | Bulk follow/unfollow, automated likes, unsolicited replies |
| agent29 Simple Poster | B | Original-post engine: shitposts, fact+joke, questions, dev posts, "@grok" posts, remixes of viral formats, hot takes, verified puzzles, trend jokes, quote posts; up to 500 posts/day; night "sprints" | Autonomous posting at spam volume, trend automation; content is the most reusable part |
| agent30 DM Support | B | Mass DMs to mutuals/new followers ("turn on 🔔 for my posts and I'll do the same"), 150–250/day, types the X Chat passcode, likes/replies to notifications and bell posts | Unsolicited bulk DMs, reciprocal-engagement scheme, automated likes |
| agent31 Unfollow Cleaner | B | Unfollows unverified/non-follow-back accounts, up to 400/day | Bulk unfollowing |
| agent32 Supervisor | B | Restarts agents, closes duplicate windows, parses logs for X warnings, pauses 30 min after a limit then resumes, auto-raises like/DM rates when "safe", e-mails summaries | Exists to operate just below X's enforcement thresholds |
| agent33 Dashboard | B | Local web UI on 127.0.0.1:8765, Three.js 3-D view, LLM chat that can emit `ACTION restart/posts/penalty` lines that are executed | Control plane; security issues §8 |
| x_reply_budget | B | Shared reply/like/total budgets per "X day" (05:30 IST), night caps, reads control JSON | Budget logic only |
| x_mailer | B | Gmail SMTP alerts with queued outbox | Hard-coded third-party default recipient |

---

## 4. How content generation works

### 4.1 Package A (agent17, agent22)
- **Single-shot generation**: system prompt + random seed from `config.TECH_POST_SEEDS` + 5 sampled style examples, `max_tokens=110`, `temperature=0.93`. Up to 4 attempts, then a canned fallback from `config.TECH_POST_FALLBACKS`.
- **Prompt/seed mismatch**: the system prompt says "strictly AI, quantum computing or technology" but `STYLE_EXAMPLES`, `_SHITPOST_SEEDS` and `_MOTIVATION_SEEDS` in the same file are generic life humour and motivation. The history file shows the output followed the seeds, not the rule (see §10).
- **Quote hooks**: a keyword regex gates tech topics, then one LLM call; fallback lines are generic.
- **Replies**: language detected by Devanagari range or Hinglish word hits (≥2, or ≥1 in ≤6 words); English/Hinglish/Hindi prompts; 7 canned fallbacks per language.
- **agent22**: persona prompt + per-slot JSON spec (`photo_prompt`, `photo_query`, text); `_extract_json` uses a greedy `\{.*\}` regex, so any brace in prose breaks parsing.

### 4.2 Package B (agent29): the strongest part of the codebase
- **Generate-6 → self-pick → separate judge → threshold**: the writer returns 6 numbered candidates plus `BEST: n`; a second LLM call at `temperature=0.2` scores each 1–10; candidates under `MIN_SCORE=7` are rejected; ties go to the writer's pick.
- **Fact preservation check** (`_fact_ok`): every number in the source fact must appear in the output and ≥60% of its 4+-letter words must survive. Cheap, deterministic, worth keeping.
- **Puzzle verification**: generator outputs `PUZZLE:` and `ANSWER:`; an independent solver call at `temperature=0` solves it blind; answers are normalised and compared, with an LLM equivalence check as tie-break; "AMBIGUOUS" rejects. Worth keeping, and should be upgraded with a deterministic solver for arithmetic.
- **Remix of viral formats** with a 4-gram overlap limit and a `NEWSY` regex that rejects news-like claims.
- **Trend jokes** gated by a `SAFE/SKIP` classifier.
- **Mode mix** learned from views by `agent29_brain` (missing), overridable by `post_modes` in the control file.
- Hard style rules per mode (lowercase, ≤22 words, no hashtags/emojis, no politics/religion, "never invent statistics").

---

## 5. How LLM routing works (inferred)

- Single entry point `llm_router.chat(messages, max_tokens, temperature, prefer=[...], effort=...)`. Implementation not supplied.
- `prefer` lists seen: `["gpt-oss-120b", "gemini", "qwen"]` and `["gpt-oss-120b", "qwen"]`. These are substring preferences, not pinned model IDs.
- Per HOW_TO_USE.pdf: Groq key required; Gemini, Cerebras and OpenRouter keys are optional fallbacks "when Groq hits rate limits". All free tiers.
- `agent7` bypasses the router and calls `groq_client.generate_reply` directly: two routing paths.
- `max_tokens` varies from 65 to 2,500 for the same kind of short post, suggesting it was raised to work around reasoning models spending tokens before answering.
- **No usage, cost or token accounting anywhere.** No per-provider budget. Errors are caught and turned into empty strings, which trigger canned fallbacks, so provider outages silently become repeated stock posts.
- No structured output: every response is parsed by regex (`^\(?(\d)[\.\):]`, `(\d+)\s*[:\-=]\s*(\d+)`, `PUZZLE\s*:`), and these regexes fail silently on format drift.

---

## 6. How state and deduplication work

| Mechanism | Where | Problems |
|---|---|---|
| `agent17_history.json` (posts, qts, per-day counters) | agent17 | Whole 1.3 MB file is re-read and re-written on **every** post and QT (`_load_history` inside `_save_post`); non-atomic `json.dump` straight onto the file, so a crash mid-write corrupts history; all write errors swallowed |
| `posted_tweets.txt` | 17, 22 | Shared append-only log used as cross-agent dedup; parsed by splitting on `]` |
| `state.json` via `state_store` | 7, 17, 18 | `agent18._mark_replied` bypasses `state_store` and rewrites the shared file directly: lost-update race with any other writer |
| `agent22_history.json`, `_state.json`, `_followed.json`, `_quoted.json` | 22 | Relative paths resolved against the current working directory, so running from another folder silently starts with empty dedup |
| `agentNN_state.json`, `agent29_posts.json`, `logs/*.txt` budgets | B | Many writers, few atomic writes (only x_mailer and dashboard use tmp+`os.replace`) |
| Jaccard word-set similarity | 17 (0.45), 22 (0.5), vht (0.35, external) | Four separate implementations, different thresholds; agent17 takes `list(set)[-400:]` as "recent" but Python sets are unordered, so it compares against an arbitrary 400 posts, not the latest |

---

## 7. Image generation and browser automation

**Images**
- agent17: PIL-drawn Pythagoras triangle using `arial.ttf` (Windows-only font path); `free_image_gen` (missing); `IMAGE_POST_PROBABILITY = 0.0` while the docstring promises images on ~70% of posts.
- agent22: `image.pollinations.ai` (Flux model) with a **spoofed `Referer: https://pollinations.ai` and generic browser User-Agent**, no API key, no licence check; Pexels photos/videos if a key is set.
- agent29: `agent29_imgpuzzle` (missing).

**Browser automation**
- Playwright persistent Chromium contexts; one profile per agent in Package B.
- Session sharing by exporting cookies from agent29's profile into `x_session_cookies.json` and injecting them into the other three profiles with `context.add_cookies`.
- Selectors on `data-testid` attributes plus coordinate clicks (`vp["width"] * 0.443`) for the X Chat passcode screen.
- "Human" timing helpers (`human_pause`, `human_type`, `human_scroll`) exist to make scripted activity look manual.
- Deletes Chromium `SingletonLock`/`SingletonCookie` files recursively before launch.
- Persistently changes Windows power settings (`powercfg` lid-close = do nothing on AC **and battery**) in agents 7, 17, 28, 29.

---

## 8. Bugs and reliability issues

| # | File | Issue | Impact |
|---|---|---|---|
| B1 | agent17 `_is_duplicate` | `list(_all_posted_texts)[-400:]` on a set is not "most recent" | Near-duplicates of recent posts pass |
| B2 | agent17 `_save_post`/`_save_qt` | Full-file reload + non-atomic rewrite per post | O(n) I/O per post; corruption on crash; history already 1.3 MB |
| B3 | agent17 | Docstring (50–60 posts, 70% images, 15–20 QTs, 100K target) disagrees with constants (20, 0.0, 10, 150K) | Operators cannot trust documentation |
| B4 | agent17 | `est_verified_impr` adds a fixed 6,000/9,000 per post and 8,000 per QT | Dashboard shows invented numbers (5.19M "verified impressions" on 2026-11-19) |
| B5 | agent17 vs history | Current code restricts QTs to AI/tech targets, but the history shows ~50% of 1,690 QTs went to news/politics accounts through 2026-11-29 | The running code is not the code that was shared |
| B6 | agent18 | Writes `state.json` directly, outside `state_store` | Lost updates between agents |
| B7 | agent22 | `_extract_json` greedy regex | Silent parse failures |
| B8 | agent22 | Relative state paths depend on CWD | Silent dedup reset |
| B9 | agent29 `next_gap` | `_c` is referenced in later `try` blocks when the first block may not have bound it; NameErrors are swallowed | Pacing overrides silently ignored |
| B10 | agent29 | Hard-coded sprint window `2026-11-13 20:10` → `2026-11-14 05:30` IST and `agent30._RAMP` dates | Dead code paths; edits by date instead of config |
| B11 | all | 187 bare `except Exception:` blocks, most with `pass` | Failures invisible |
| B12 | agent33 | Restart uses `taskkill /PID` from a cached process scan | PID reuse can kill an unrelated process |
| B13 | agent32 | Health and limit detection by regex over log text | Any log wording change breaks safety logic |
| B14 | launchers | `C:\Users\<name>\anaconda3\python.exe` hard-coded | Runs only on the author's machine |
| B15 | package A | `TWEET_LOG` vs `TWEET_LOG_FILE`: agent17 uses an absolute path, agent22 a relative one for the same "shared" file | Cross-agent dedup only works if both run from the same folder |
| B16 | agent17 | Hallucinated "facts" are published (see §10) | Reputational and Community Notes risk; Community-Noted posts are ineligible for rewards |

---

## 9. Duplicate or redundant functionality

- Two LLM client paths (`llm_router` and `groq_client`).
- Four dedup implementations with three thresholds.
- Three language detectors (agent17 `_HINGLISH_WORDS`, agent18 `_HINDI_WORDS`, agent28/30 `NON_LATIN_RE`).
- Three `keep_awake` / `enable_windows_keepalive` implementations.
- Three `ensure_login` implementations that inject the same cookie file.
- Two `log()`/`load()`/`save()` patterns per agent instead of shared utilities.
- Two dashboards (agent17 `print_dashboard` CLI and agent33 web).
- agent22 imports agent18 for its reply engine, triggering agent18's import-time disk load.
- Reply generation exists in 17, 18, 22, 28, 30 with near-identical "positive, funny, short" prompts.

---

## 10. Evidence from `agent17_history.json`

This is real output data, not code. The file does not say which account it belongs to.

| Metric | Value |
|---|---|
| Date range | 2026-11-18 23:15 to **2026-12-01 13:11** (naive local timestamps, most likely IST) |
| Original posts logged | 3,445 (3,426 unique texts) |
| Quote posts logged | 1,690 |
| Peak day | 491 posts + 281 QTs on 2026-11-19 |
| Hours used | Posts in every hour of the day, including 00:00–05:00 |
| Image posts | 1 |
| Hashtags / questions | 0.1% / 1.2% of posts |
| Top QT targets | MarioNawfal 428, zerohedge 425 (together 50.5%), PopBase 156, unusual_whales 85, DailyLoud 75, elonmusk 70 |
| "Estimated verified impressions" | 5,194,000 on 2026-11-19: fabricated by fixed constants (B4) |

**The latest entry is about 30 minutes before this audit started.** If this file was copied from a live installation, agent17 was posting this morning. vi should confirm which account it runs on (OPEN_QUESTIONS Q1).

Observed content problems in sampled posts (quoted from the file):
- Fabricated facts: "the hand mirror was actually invented as a deadly weapon in ancient rome", "saying 'bittersweet' activates both pleasure and pain centers at once, making the feeling 20% more intense".
- Fabricated tech news: "OpenAI's GPT-4o now streams multimodal embeddings in real-time…".
- Off-brand political/news hot takes as QTs on news accounts, including invented events ("the only car the pope can't sell is the one that saved him from the snake bite").
- Generic motivation ("comfort is just fear in a hoodie") mixed with tech explainers. No consistent voice.

---

## 11. API provider assumptions and outdated models

- Assumes free-tier Groq is always available and that fallbacks are free; no budget, so the design breaks as soon as any paid provider is added.
- Model preference by loose substring (`"gemini"`, `"qwen"`), so the actual model can change underneath without notice.
- Passes `temperature` on every call. On the current Anthropic API version, `temperature`/`top_p`/`top_k` are rejected with a 400, and current Claude models are steered with `effort` instead. A new provider layer must treat sampling parameters as per-provider capabilities.
- Uses pollinations.ai as if it were an API with guaranteed terms; it is an unauthenticated public endpoint accessed with a spoofed Referer.
- LLM prompts contain dated "knowledge" (e.g. "in 2026", named model versions) that will go stale and encourage the model to invent current events.

---

## 12. Hard-coded limits and configuration problems

| Setting | Value | Where |
|---|---|---|
| Posts per day | max 500, target 490 (dashboard allows 450–900) | agent29, control JSON, agent33 `set_posts` |
| Replies per day | 2,100 default; **100,000** in the shipped example control file with `"no_reply_limits": true` | x_reply_budget, `agent32_control.example.json` |
| Total posts+replies / 24 h | 1,950 / 2,300 / 2,600 (three different constants) | agent32 `ROLLING_GUARD`, `TOTAL_CAP`, x_reply_budget |
| Likes | 700–900/day, 30 per 30 min | x_reply_budget, control JSON |
| Follows | 400/day (agent28), 120/day (agent22) | env defaults |
| Unfollows | 150/day (agent28), 400/day (agent31) | env defaults |
| DMs | 150 → 200 → 250/day by date | agent30 `_RAMP` |
| Reply gap | 0 s allowed (`reply_min_gap: 0`) | control JSON |
| Targets | 150,000 (agent17), 60,000 (agent33) verified impressions/day | constants |
| Handle | `your_handle` hard-coded in 4 files | B |
| Comments recording limits hit | "X refused posts at ~2,170 on 14 Nov", "96/h … X 'something went wrong' + posts refused" | agent32 |

The comments in agent32 record that X already throttled the account several times and the response was to tune the bot to stay just under the observed limits.

---

## 13. Security vulnerabilities (summary)

Detailed in SECURITY_REVIEW.md. Highest severity:
1. A full Chromium profile used to log into X is in a shared folder.
2. Session cookies exported to plaintext `x_session_cookies.json` and copied across profiles.
3. X Chat (encrypted DM) passcode kept in plaintext `.env` and typed by automation.
4. Dashboard LLM executes `ACTION` lines while its context includes untrusted text scraped from X (indirect prompt injection into process control).
5. Alert e-mails default to a hard-coded third-party personal address when `ALERT_EMAIL_TO` is unset.
6. Persistent OS power-policy changes; deletion of browser lock files; `taskkill` by stale PID.
7. Unpinned CDN scripts without Subresource Integrity on the control dashboard.

---

## 14. Migration assessment

**Verdict:** nothing in either package should be migrated as code. The fleet is built to automate the actions X prohibits (likes, follows, unfollows, unsolicited replies and DMs, non-API scripting), and its reliability layer exists to evade X's enforcement. The Lokesh Growth OS requirements exclude all of that. The useful material is a handful of **content-quality patterns and prompt constraints**, which should be re-implemented with typed I/O, tests and a provider ledger.

### 14.1 Retain as patterns (re-implement, do not copy)

| Pattern | Source | New home |
|---|---|---|
| Generate N candidates → independent judge with a rubric → threshold → pick | agent29 `make_tweet`, `make_dev_post`, `_judge` | Editor Agent scoring stage; scores as Pydantic objects, not regex |
| Fact-preservation check (numbers and key words must survive) | agent29 `_fact_ok` | Fact Checker deterministic pre-check |
| Puzzle generator + blind solver + answer equivalence | agent29 `make_puzzle` | Puzzle Generator; add deterministic evaluation (Python `ast`-safe arithmetic or SymPy) before any LLM solver |
| News-claim filter (`NEWSY` regex) and "never invent statistics" rule | agent29 | Brand Guardian / Fact Checker rule set |
| 4-gram overlap limit against a source post | agent29 `_ngrams` | Originality check vs. competitor and own corpora |
| Trend SAFE/SKIP classifier | agent29 `TREND_CHECK` | Trend Discovery safety gate (output to a human, never auto-post) |
| Hindi / Hinglish / English detection | agent17 `detect_language` | Shared `lang` utility; replace word lists with a tested classifier plus Devanagari check |
| Topic libraries: Indian-life humour angles, dev pain points, honest tech questions, hot-take topics | agent29 constants | Seed data for the Content Idea Agent (review each item; drop engagement-bait phrasing) |
| X-day boundary at 05:30 IST (= 00:00 UTC) | x_reply_budget | Analytics date bucketing |
| Atomic write via temp file + `os.replace` | x_mailer, agent33 | Irrelevant once state is in SQLite, but keep for exports |
| Localhost binding + Origin check | agent33 | Dashboard baseline, extended with Host check and CSRF token |

### 14.2 Discard

| Item | Reason |
|---|---|
| agents 7, 18, 28, 30, 31 entirely | Exist to perform prohibited automated engagement |
| agent17 phases 1 and 3, `_boost_post_velocity` | Automated likes/replies, bulk quotes, self-engagement manipulation |
| agent22 persona and slot engine | Fictional persona presented as a real person; autonomous posting |
| agent29 posting loop, `next_gap`, sprints, catch-up, daily targets | Autonomous publishing at spam volume; OCR-ineligible by definition |
| agent32 supervisor | Limit-evasion controller |
| agent33 LLM `ACTION` channel and 3-D UI | Unsafe control path; no value for a drafting tool |
| All Playwright/browser utilities, cookie sharing, profile handling, passcode entry | Non-API automation; credential exposure |
| `powercfg`, lock-file deletion, `taskkill` logic | System-level side effects |
| Canned fallback posts | Hide failures as content |
| `est_verified_impr` and any invented metrics | Fabricated data |
| pollinations.ai with spoofed Referer | Terms and provenance unknown |
| `x_mailer` hard-coded recipient | Data leakage |
| `agent17_history.json` as training data | Contains fabricated facts and off-brand political takes; use only as a negative example set |

### 14.3 Risk of carrying over hidden behaviour
The missing helper modules (`llm_router`, `browser_utils`, `agent29_brain`, etc.) were never reviewed. If they are supplied later, they must be audited before any reuse. Do not install the original `requirements.txt`; it is unpinned and unseen.
