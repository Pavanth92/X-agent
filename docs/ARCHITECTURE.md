# Architecture (v1)

One Python 3.13 package, one SQLite database, one local model server. No services of its own: the dashboard runs when you start it, and a scheduled tick runs for seconds to minutes.

```
sources ─► SafeFetcher ─► source_items ─► enrich (evidence, duplicates, ranking)
                                              │
      planner ◄─ strategy weights ◄─ topics per niche
         │
  5 candidates ─► rule checks + judge ─► editor + fact re-check ─► package (thread, brief)
                                                                      │
                                               review queue ─► human approval ─► ready
                                                                      │
                              manual post on X ─► link + numbers ─► optimiser (versioned)
```

| Package | Job |
|---|---|
| `lgo.research` | Fetching, sources, evidence levels, enrichment, text checks |
| `lgo.content` | Prompts, evaluation, editor, packages, pipeline |
| `lgo.creative` | Briefs, verification, image prompts, manual providers, asset checks |
| `lgo.studio` | Package and asset lifecycle, monetisation |
| `lgo.experiments` | Niches, experiments, manual metrics |
| `lgo.strategy` | Feedback, optimiser, performance, evaluation records |
| `lgo.ops` | Scheduler tick, run lock, planning, backup, stop switch |
| `lgo.orchestrator` | Job queue and worker (leases, retries, idempotency) |
| `lgo.providers` | Model router, budget gate, ledger, Ollama and fake adapters |
| `lgo.api` | FastAPI dashboard, Jinja2 templates, vendored HTMX |
| `lgo.db` | Models, session (WAL, foreign keys), migrations 0001 to 0006 |
| `lgo.importers` | Official X archive importer |

Rules that shape it: a person approves everything that leaves the machine; missing numbers are never zero; every job is idempotent and leased; migrations back up first; `source_items` is never rebuilt, because its full-text triggers would be lost; model output is validated by schema and treated as data.

Configuration: `config/automation.yaml` (limits, stop switch), `sources.yaml`, `creative.yaml`, `providers.yaml`.

More: [CONTENT_PIPELINE.md](CONTENT_PIPELINE.md), [CONTENT_STUDIO.md](CONTENT_STUDIO.md), [CREATIVE_PRODUCTION.md](CREATIVE_PRODUCTION.md), [DAILY_OPERATIONS.md](DAILY_OPERATIONS.md), [NICHE_EXPERIMENTS.md](NICHE_EXPERIMENTS.md), [IMPLEMENTATION_DECISIONS.md](IMPLEMENTATION_DECISIONS.md). The original pre-implementation plan is in [ARCHITECTURE_PLAN.md](ARCHITECTURE_PLAN.md).
