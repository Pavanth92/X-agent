# Lokesh Growth OS

An open, local-first content system for growing one X (Twitter) account. It researches public sources, drafts posts with a local AI model, checks them against brand rules, builds image briefs, keeps a review queue, and learns from what you approve and from the numbers you enter.

Everything runs on your own computer. The model runs through [Ollama](https://ollama.com), so there are no API bills. The app never logs in to X and never posts, likes, follows or DMs on its own. You review each draft and post it yourself.

Fork it, change the prompts, pillars and rules, and make it yours.

![Dashboard](docs/screenshots/dashboard-2026-12-01.jpg)

## What's in this repo

| Folder | What it is |
|---|---|
| `src/lgo/` | The app: a Python 3.13 package with a FastAPI + HTMX dashboard, a SQLite database, and a job scheduler. |
| `config/` | Plain YAML files you edit to tune it: content pillars, brand rules, sources, model settings, schedule. |
| `alembic/` | Database migrations. |
| `tests/` | 430+ tests (unit, integration, security). |
| `scripts/windows/` | Optional Windows Task Scheduler setup for daily runs. |
| `docs/` | Design docs, decisions, the forensic audit of the old bots, and dashboard screenshots. |
| `content-engine/` | A simpler, prompt-only version: one prompt you run in an AI chat each day, plus its memory files and a sample day's output. |
| `legacy-x-agents/` | The older browser-automation bots this project replaced. Kept for reference only. Read the warning in that folder first. |

## How it works

```
public sources (RSS, GitHub, arXiv, HN, ...)
        │  research: fetch, dedupe, rank by freshness and evidence
        ▼
   topic ideas ──► drafting with a local model (qwen3 via Ollama)
        │                     │
        │          checks: brand rules, facts need sources, hook and clarity scores
        ▼                     ▼
   creative briefs     review queue (you approve, edit or reject)
                              │
                              ▼
                 you post by hand, then enter the numbers
                              │
                              ▼
          learning: which pillars, formats and niches actually work
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (the short version) and [docs/ARCHITECTURE_PLAN.md](docs/ARCHITECTURE_PLAN.md) (the full design).

## Quick start

You need [uv](https://docs.astral.sh/uv/), Python 3.13 (uv installs it) and Ollama.

```bash
ollama pull qwen3:4b
git clone https://github.com/Pavanth92/X-agent.git
cd X-agent
cp .env.example .env          # set LGO_X_HANDLE to your handle
uv sync --locked
uv run lgo init-db
uv run lgo serve
```

Open http://127.0.0.1:8765/. The dashboard only listens on your own machine.

Step-by-step setup for Windows is in [docs/INSTALLATION.md](docs/INSTALLATION.md). Daily use is in [docs/OPERATIONS.md](docs/OPERATIONS.md).

### Commands

| Command | What it does |
|---|---|
| `lgo serve` | Start the dashboard on 127.0.0.1 |
| `lgo init-db` | Create or upgrade the database (backs up first) |
| `lgo tick` | Run one scheduled cycle by hand |
| `lgo schedule` | Show or change the daily schedule (`--enable`, `--disable`, `--at`, `--days`) |
| `lgo worker [--once]` | Run queued jobs now |
| `lgo backup` / `lgo restore FILE --yes` | Back up or restore the database and uploads |
| `lgo bench MODEL...` | Benchmark local models |
| `lgo import-archive ZIP` | Import your official X data archive (read-only) |

## Fine-tuning it for your own account

Most changes need no code:

- **What you post about:** `config/pillars.yaml`
- **What a post must never do:** `config/brand_rules.yaml` (regex, list or model-graded rules)
- **Where research comes from:** `config/sources.yaml`
- **How much it drafts and how strict it is:** `config/automation.yaml` (`daily_draft_target`, `min_score`, ...)
- **Which local model:** `config/providers.yaml` (try `qwen3:8b` for better drafts on a stronger machine; see [docs/OLLAMA_BENCHMARK.md](docs/OLLAMA_BENCHMARK.md))
- **Visual style for image briefs:** `config/creative.yaml`
- **The operator (scheduling, auto-decisions, publishing mode):** `config/operator.yaml`, explained in [docs/OPERATOR.md](docs/OPERATOR.md)

For deeper changes:

- **Prompts:** `src/lgo/content/prompts.py`
- **Drafting pipeline and scoring:** `src/lgo/content/pipeline.py`, `src/lgo/content/evaluate.py`
- **Research ranking:** `src/lgo/research/`
- **Strategy and learning:** `src/lgo/strategy/`, `src/lgo/operator/learning.py`
- **Database models:** `src/lgo/db/models.py`. Add an Alembic migration for any schema change.

Run the checks before you commit:

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

## Publishing

Publishing is off by default (`publishing_mode: "off"`). The design only allows posting through an official scheduling tool's API (Buffer, Typefully or Metricool), never by logging in to the X website. The reasons and the options are in [docs/X_INTEGRATION_DECISION.md](docs/X_INTEGRATION_DECISION.md) and [docs/ZERO_COST_PUBLISHING_OPTIONS.md](docs/ZERO_COST_PUBLISHING_OPTIONS.md).

## The prompt-only version

If you don't want to run the app, `content-engine/RUN_PROMPT.md` is a single prompt you can paste into an AI chat each day. It reads the strategy and memory files in that folder, does the research, and writes a day's drafts. `content-engine/daily_posts/2026-12-02.md` is an example of its output.

## Docs map

| Topic | File |
|---|---|
| Why the old bots were replaced | [docs/FORENSIC_AUDIT.md](docs/FORENSIC_AUDIT.md), [docs/MIGRATION_PLAN.md](docs/MIGRATION_PLAN.md) |
| Content strategy | [docs/CONTENT_STRATEGY.md](docs/CONTENT_STRATEGY.md) |
| Content pipeline and studio | [docs/CONTENT_PIPELINE.md](docs/CONTENT_PIPELINE.md), [docs/CONTENT_STUDIO.md](docs/CONTENT_STUDIO.md) |
| Niche experiments | [docs/NICHE_EXPERIMENTS.md](docs/NICHE_EXPERIMENTS.md) |
| Image briefs | [docs/CREATIVE_PRODUCTION.md](docs/CREATIVE_PRODUCTION.md) |
| Daily operations | [docs/DAILY_OPERATIONS.md](docs/DAILY_OPERATIONS.md), [docs/OPERATIONS.md](docs/OPERATIONS.md) |
| Importing your X archive | [docs/DATA_IMPORT_AND_RETENTION.md](docs/DATA_IMPORT_AND_RETENTION.md) |
| Security | [SECURITY.md](SECURITY.md), [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) |
| Design decisions and open questions | [docs/IMPLEMENTATION_DECISIONS.md](docs/IMPLEMENTATION_DECISIONS.md), [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) |
| Build history | `docs/PHASE1_*`, `docs/PHASE2_*`, [RELEASE_NOTES.md](RELEASE_NOTES.md) |

## Screenshots

| | |
|---|---|
| ![Research](docs/screenshots/research-ranked-2026-12-01.jpg) | ![Review queue](docs/screenshots/review-queue-2026-12-01.jpg) |
| ![Content studio](docs/screenshots/content-studio-2026-12-01.jpg) | ![Analytics](docs/screenshots/analytics-verdict-2026-12-02.jpg) |

## Keeping secrets out

`.gitignore` already blocks the database, `.env`, browser profiles, cookie files, X archives and logs. Never commit a browser profile or `x_session_cookies.json`: either one is a logged-in X session.

## License

MIT. See [LICENSE](LICENSE).
