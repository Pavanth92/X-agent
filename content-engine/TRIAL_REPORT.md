# Daily content engine: trial run report

Run: 2026-12-01, 14:56–15:01 UTC (20:26–20:31 IST). One-off trial. **No scheduled task has been created.** Nothing was posted, liked, followed or sent on X.

## Result
13 drafts for 2026-12-02, each fact-checked against a source read in the same run, with no first-person claims. 10 rest on primary sources. P13 is the weakest and is the first to cut.

## Output tree
```
content-engine/
├── TRIAL_REPORT.md                      this file
├── RUN_PROMPT.md                        the prompt the daily task would run (for review)
├── daily_posts/2026-12-02.md            13 drafts + schedule table
├── research/2026-12-02.md               sources, quality ratings, rejected stories, shortfall
├── analytics/content_performance.md     empty: no data yet, rules for when data arrives
├── strategy/content_pillars.md          v0 pillars and rules
└── memory/
    ├── verified_profile.md              PENDING, no verified facts
    └── published_content_index.md       0 confirmed published; 13 drafted ideas for de-duplication
```

## Sample posts
**P05 (educational):** "Anthropic moved its Messages API from Python to Rust, with Claude agents doing much of the work. In April, the Rust version passed about 98% of its tests. Yet only about a quarter of production inputs gave matching output. Passing tests is not the same as behaving the same."

**P10 (data-grounded take, needs Lokesh's agreement):** "Indian AI startups raised a record $1.6B in the first nine months of 2026, per Tracxn. Under the headline: rounds fell from 149 to 87, the top 10 deals took ~90% of the money, and one $600M round was ~37% of it. Record funding. Fewer companies getting it."

**P08 (practical):** "Running local models in Ollama or llama.cpp? The chat template in a GGUF file is applied to every prompt. A researcher scanned 3.27M Hugging Face repos and found 5 models with templates pushing malicious commands. Pin a reviewed template. Never run commands a model gives you."

## Source quality
| Quality | Posts |
|---|---|
| Primary, high (research org, company engineering/security blog, government) | P01, P02, P03, P04, P05, P06, P07, P11, P12, P13 |
| Primary, medium (independent researcher, unconfirmed) | P08 |
| Secondary data reporting naming its data source | P09 (Entrackr), P10 (Tracxn via press) |

Aggregator roundups were used only to find stories, never as evidence. Seven stories were rejected (details in the research file), mainly for being political, unverifiable at the primary source, or behind a paywall.

## Resource needs (measured on this trial)
| Item | This trial | Notes |
|---|---|---|
| Wall time | about 5 minutes | Search and page reads dominate. Expect 5–15 minutes on a slower news day |
| Web searches | 5 | |
| Page reads | 13 | about 1 per post: every claim is checked at its source |
| Model usage | roughly 100k–150k tokens in, 15k–20k out (estimate, not metered) | Most of the input is pages read and the strategy docs. Counts against vi's Claude plan usage; no separate API bill |
| Cost of X access | ₹0 | No X API, no login, no scraping |
| Lokesh's time | about 10–15 minutes a day | Read 13 drafts, cut or edit, paste into X's scheduler |

## Gaps that limit the output
1. **Voice can't be preserved yet.** No archive, no samples, no verified facts. Drafts use a neutral voice and no "I/my". Fill `memory/verified_profile.md` and add 5–10 real posts to fix this.
2. **Duplication can only be checked against drafts and the reference log**, not against Lokesh's past posts, until his archive arrives.
3. **No learning loop yet.** `analytics/content_performance.md` is empty, and posting times are placeholders.

## Things to decide before scheduling
1. **13 a day vs the strategy's 2–4 a day.** A news-driven day gave about 10 strong distinct ideas; 13 every day will lean on repeated sources. Suggest generating 13 but labelling the top 4–6 as "recommended to post".
2. **Original Content Rewards.** X's terms say content "created or posted using automated means" is ineligible. Lokesh editing and posting by hand reduces that risk but cannot guarantee eligibility.
3. **Opinion posts (P04, P10).** These are marked "needs Lokesh's agreement" and should not be posted as his view unless they are.
4. **Schedule.** When approved: one Cowork scheduled task, daily at 05:30 IST, running RUN_PROMPT.md, writing `daily_posts/<date>.md` and `research/<date>.md`, skipping if today's file already exists (prevents duplicate runs).
