# Release notes

## 1.0.0 (2 December 2026)

First stable release.

**What it does:** research from Hacker News, arXiv and the GitHub Changelog; ranked topics per niche; drafts, independent judging, editing and fact re-checks with a local model; content packages (posts, threads, graphics, carousels, video plans); manual image workflow with versions and human approval; review queue; experiments; manual performance entry; a conservative, versioned optimiser; a daily scheduled run with recovery; backup and restore.

**What it never does:** log in to X, post, like, follow, reply, message, or spend money on cloud AI.

### Known limitations

- The daily 07:00 run has not yet been observed running unattended. A run started through Task Scheduler was verified.
- No posts have been published, so audience and commercial learning is untested on real data.
- Creative briefs depend on a small model. On nine real items, 6 to 7 were usable per round. Video plans and charts are unreliable; quote cards need a source that quotes a named person. When a brief fails, the post is kept without it and the reason is shown.
- The fact re-check uses the same small model. It can miss errors or drop correct lines.
- Some facts in briefs stay close to the source wording; shorten them before use.
- arXiv uses the daily RSS feed because its API refuses this laptop. The feed is empty at weekends and is read only up to 2 MB.
- Only abstracts and summaries are available for most items, so full-article formats are rare.
- Package formats are analysed but not adjusted automatically; only post styles and niches are.
- Runs need the user to be signed in. Ticks run every 30 minutes.
- The X archive import exists but has not been used with a real archive.
- Windows only for scheduling; other systems are untested.

## Unreleased: 2.7 (branch phase2.7)

Autonomous operator: always-on supervisor, automatic editorial decisions, publishing queue and handoff (off), metrics ingestion, controlled tests, alerts. See docs/OPERATOR.md. Publishing is not integrated.
