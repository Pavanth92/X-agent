# Phase 2 Decisions Requiring vi's Approval

Date: 2026-12-01. Nothing in Phase 2 starts until P2-D1 is approved. Each item has a recommended default; "approve all defaults" is a valid answer.

| ID | Decision | Options | Recommended |
|---|---|---|---|
| P2-D1 | Approve the Phase 2 plan and build order (PHASE2_IMPLEMENTATION_PLAN.md §6) | approve / change | Approve |
| P2-D2 | Allow outbound internet access for the Research Agent, limited to an allowlist of public sources | yes / manual paste only | Yes, allowlist only |
| P2-D3 | How scheduled work is triggered | (a) only when vi runs `lgo tick` or presses a button; (b) a Windows Task Scheduler entry that runs `lgo tick` while vi is logged in; (c) a foreground loop vi starts | (a) first, then (b) after the resume tests pass |
| P2-D4 | Autonomy target for Phase 2 | L1 (research only) / **L2** (research + drafts into the review queue) | L2, with daily caps |
| P2-D5 | Daily caps for unattended work | e.g. ideas/day, drafts/day, fetches per source/day | **Superseded 2026-12-01:** target 13 gate-passing drafts/day, no filler, backlog pause at 26 (IMPLEMENTATION_DECISIONS §6). Fetches: 4 per source/day |
| P2-D6 | Initial source list | vi supplies feeds; candidates: Hacker News API, chosen GitHub repos' releases, arXiv cs.AI/cs.CL, 5–10 RSS feeds on business/AI/building | vi picks (PHASE2_DATA_REQUIREMENTS R5) |
| P2-D7 | New dependencies | `defusedxml` (runtime), `hypothesis` (dev) | Approve |
| P2-D8 | Store full article text or only snippets; add an HTML extractor | full text capped at 200 KB + snippets / snippets only; extractor now or later | Capped full text, no HTML extractor yet |
| P2-D9 | Evaluation thresholds (PHASE2_EVALUATION_DESIGN.md §3) | accept / adjust | Accept, revisit after the first run |
| P2-D10 | First-person policy when a fact is missing | fail (block) / warn | **Fail** |
| P2-D11 | Opinions in drafts | only opinions vi entered as `opinion` facts / any opinion phrased as a question | Only verified opinions; otherwise phrase as a question |
| P2-D12 | Reference posts (e.g. `your_handle`) pasted by vi | use for originality checks only / also as style examples | Originality checks only |
| P2-D13 | `qwen3:8b` | keep for side-by-side eval / remove (frees 5.2 GB) | Keep until the first eval run |
| P2-D14 | Same model as writer and judge (qwen3:4b) | accept with calibration against vi's labels / allow a cloud judge (needs budget > ₹0) | Accept with calibration; budget stays ₹0 |
| P2-D15 | Labelling time vi can give | per week | ~1 hour/week during Phase 2 |

## Carried over, still unresolved (not needed for Phase 2)

- **Q8 X automation / human-control rule.** Phase 2 does not need it, because nothing is published. It stays unresolved and is not treated as approved.
- Q2/Q4 (Lokesh's posts and verified background) are **data**, not decisions, but Phase 2's voice and personal-angle work cannot start without them (PHASE2_DATA_REQUIREMENTS R1, R2).
- Q14 legacy `browser_profile` copies on the laptop.
