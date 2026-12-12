# Phase 2 Schema Proposal (migration 0002)

Status: **APPROVED and implemented 2026-12-01** as `alembic/versions/0002_phase2_content_intelligence.py`, with vi's corrections:
- `imports` is unique on **(kind, content_hash)**, not on the hash alone, so the same file imported as a different kind keeps both records.
- FTS5 tables are created after the batch table rebuilds and then **rebuilt** from existing rows.
- Migrations run with foreign keys off during table rebuilds, then `PRAGMA foreign_key_check` must return nothing or the migration fails.
- The downgrade's data loss is listed in the migration docstring and tested.
- Tested on a seeded Phase 1 database and on a disposable copy of the real `data/lgo.db`. The real database was backed up to `C:\Users\you\Desktop\x\lgo-backups\` (outside Git) before upgrading.
- Added `source_fetches.resolved_ip` (records the pinned IP for each fetch).

The original proposal text follows for reference. The draft below was not in `alembic/versions/` at proposal time. Single source of truth stays `data/lgo.db` (SQLite, WAL). All IDs are ULIDs, all timestamps naive UTC (displayed in IST), all new enums enforced with CHECK constraints, all migrations reversible.

## 1. Summary of changes

| Change | Purpose | Capability |
|---|---|---|
| New `imports` | One row per imported file/paste (hash, kind, counts) so re-importing is a no-op | Data import |
| New `profile_facts` | Verified statements about Lokesh; the only basis for first-person claims | Brand Guardian |
| New `source_fetches` | One row per HTTP request: URL, status, bytes, hash, timing, error | Research Agent provenance |
| New `evidence_snippets` | Exact spans of a `source_item` with offsets | Research, Fact Checker |
| New `topics`, `topic_items` | Candidate topics with supporting items | Research → Strategist |
| New `claim_evidence` | Typed link claim → snippet or profile fact, with verified quote (replaces `claim_checks.evidence_ids` JSON for new rows) | Fact Checker, Brand Guardian |
| New `schedules` | Allow-listed scheduled job kinds, caps, last processed slot | Scheduler |
| New `run_steps` | Step checkpoints so retries resume instead of redoing work | Orchestrator |
| New `eval_datasets`, `eval_examples`, `eval_labels`, `eval_runs`, `eval_results` | Versioned evaluation data and results | Evaluator |
| New FTS5 tables `source_items_fts`, `evidence_snippets_fts` (+ triggers) | Local full-text retrieval, no embeddings | Research, Fact Checker |
| `jobs` + `idempotency_key` (unique), `schedule_id` | Idempotent enqueue from schedules and retries | Scheduler |
| `sources` + `tier`, `min_interval_s`, `etag`, `last_modified`, `last_fetched_at` | Source quality and polite fetching | Research, Fact Checker |
| `source_items` + `origin`, `import_id` | Provenance of every item | All |
| `ideas` + `topic_id`, `slot_key` (unique) | Idempotent ideation per schedule slot | Strategist |
| `drafts` + `candidate_no`, unique (`idea_id`, `writer`, `candidate_no`) | No duplicate candidates on retry | Strategist |
| `draft_versions` + `prompt_version` | Reproducibility | Evaluator |
| `claim_checks` + `confidence`, `source_tier`, `checker_version` | Uncertainty and quality | Fact Checker |
| `llm_calls` + `prompt_version`, `step` | Cost/latency per step | Evaluator |

No existing column is dropped or retyped, so Phase 1 data survives the upgrade and the downgrade.

## 2. Entity diagram (new and changed tables)

```mermaid
erDiagram
  IMPORTS ||--o{ SOURCE_ITEMS : "imported as"
  SOURCES ||--o{ SOURCE_FETCHES : fetched
  SOURCES ||--o{ SOURCE_ITEMS : produces
  SOURCE_ITEMS ||--o{ EVIDENCE_SNIPPETS : quotes
  TOPICS ||--o{ TOPIC_ITEMS : supported_by
  SOURCE_ITEMS ||--o{ TOPIC_ITEMS : supports
  TOPICS ||--o{ IDEAS : inspires
  IDEAS ||--o{ DRAFTS : candidates
  DRAFTS ||--o{ DRAFT_VERSIONS : versions
  DRAFT_VERSIONS ||--o{ CLAIMS : contains
  CLAIMS ||--o{ CLAIM_EVIDENCE : backed_by
  EVIDENCE_SNIPPETS ||--o{ CLAIM_EVIDENCE : cited
  PROFILE_FACTS ||--o{ CLAIM_EVIDENCE : cited
  CLAIMS ||--o{ CLAIM_CHECKS : verified
  SCHEDULES ||--o{ JOBS : enqueues
  JOBS ||--o{ RUNS : executes
  RUNS ||--o{ RUN_STEPS : checkpoints
  EVAL_DATASETS ||--o{ EVAL_EXAMPLES : contains
  EVAL_EXAMPLES ||--o{ EVAL_LABELS : labelled
  EVAL_DATASETS ||--o{ EVAL_RUNS : evaluated
  EVAL_RUNS ||--o{ EVAL_RESULTS : produces
  EVAL_EXAMPLES ||--o{ EVAL_RESULTS : scored
```

## 3. Draft migration (Alembic, for review)

```python
"""phase2 content intelligence

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"

ID = sa.String(26)


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "imports",
        sa.Column("id", ID, primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),  # x_archive | pasted_posts | approved | reference
        sa.Column("file_name", sa.String(200)),
        sa.Column("content_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("row_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("actor", sa.String(40), nullable=False),
        _ts("created_at"),
        sa.CheckConstraint("kind IN ('x_archive','pasted_posts','approved','reference','manual_source')", name="ck_imports_kind_valid"),
    )

    op.create_table(
        "profile_facts",
        sa.Column("id", ID, primary_key=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("public_ok", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("verified", sa.Boolean, nullable=False, server_default=sa.false()),
        _ts("verified_at", nullable=True),
        sa.Column("verified_by", sa.String(40)),  # always "human"
        sa.Column("note", sa.Text),
        sa.Column("superseded_by", ID, sa.ForeignKey("profile_facts.id")),
        _ts("created_at"),
        sa.CheckConstraint(
            "kind IN ('project','role','skill','education','location','opinion','preference','off_limits')",
            name="ck_profile_facts_kind_valid",
        ),
    )

    op.create_table(
        "source_fetches",
        sa.Column("id", ID, primary_key=True),
        sa.Column("source_id", ID, sa.ForeignKey("sources.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("job_id", ID, sa.ForeignKey("jobs.id")),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("final_url", sa.String(500)),
        sa.Column("status_code", sa.Integer),
        sa.Column("bytes", sa.Integer),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("error_kind", sa.String(40)),
        _ts("started_at"),
        _ts("finished_at", nullable=True),
    )

    op.create_table(
        "evidence_snippets",
        sa.Column("id", ID, primary_key=True),
        sa.Column("source_item_id", ID, sa.ForeignKey("source_items.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("start", sa.Integer, nullable=False),
        sa.Column("end", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        _ts("created_at"),
        sa.UniqueConstraint("source_item_id", "start", "end", name="uq_evidence_snippets_span"),
        sa.CheckConstraint('"start" >= 0 AND "end" > "start"', name="ck_evidence_snippets_span_valid"),
    )

    op.create_table(
        "topics",
        sa.Column("id", ID, primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.Text),
        sa.Column("pillar_id", ID, sa.ForeignKey("pillars.id")),
        sa.Column("score", sa.Float),
        sa.Column("status", sa.String(10), nullable=False, server_default="new"),
        sa.Column("slot_key", sa.String(80), unique=True),
        _ts("created_at"),
        _ts("expires_at", nullable=True),
        sa.CheckConstraint("status IN ('new','used','dismissed','expired')", name="ck_topics_status_valid"),
    )
    op.create_table(
        "topic_items",
        sa.Column("topic_id", ID, sa.ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source_item_id", ID, sa.ForeignKey("source_items.id", ondelete="CASCADE"), primary_key=True),
    )

    op.create_table(
        "claim_evidence",
        sa.Column("id", ID, primary_key=True),
        sa.Column("claim_id", ID, sa.ForeignKey("claims.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("snippet_id", ID, sa.ForeignKey("evidence_snippets.id")),
        sa.Column("profile_fact_id", ID, sa.ForeignKey("profile_facts.id")),
        sa.Column("quote", sa.Text, nullable=False),  # must occur verbatim in the snippet/fact text
        _ts("created_at"),
        sa.CheckConstraint(
            "(snippet_id IS NOT NULL) + (profile_fact_id IS NOT NULL) = 1",
            name="ck_claim_evidence_exactly_one_ref",
        ),
    )

    op.create_table(
        "schedules",
        sa.Column("id", ID, primary_key=True),
        sa.Column("name", sa.String(60), nullable=False, unique=True),
        sa.Column("job_kind", sa.String(40), nullable=False),
        sa.Column("interval_minutes", sa.Integer),
        sa.Column("daily_at_ist", sa.String(5)),  # "HH:MM"
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("daily_cap", sa.Integer, nullable=False, server_default="1"),
        sa.Column("last_slot", sa.String(40)),
        _ts("created_at"),
        sa.CheckConstraint(
            "(interval_minutes IS NOT NULL) + (daily_at_ist IS NOT NULL) = 1",
            name="ck_schedules_one_timing",
        ),
        sa.CheckConstraint("interval_minutes IS NULL OR interval_minutes >= 30", name="ck_schedules_min_interval"),
        sa.CheckConstraint("daily_cap BETWEEN 0 AND 50", name="ck_schedules_cap_range"),
    )

    op.create_table(
        "run_steps",
        sa.Column("id", ID, primary_key=True),
        sa.Column("job_id", ID, sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", ID, sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("step", sa.String(40), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("output_ref", sa.String(80)),
        sa.Column("error", sa.Text),
        _ts("started_at"),
        _ts("finished_at", nullable=True),
        # one *completed* step per job: retries reuse it instead of redoing it
        sa.CheckConstraint("status IN ('running','done','failed')", name="ck_run_steps_status_valid"),
    )
    op.create_index(
        "uq_run_steps_done_per_job", "run_steps", ["job_id", "step"], unique=True,
        sqlite_where=sa.text("status = 'done'"),
    )

    # --- evaluation ---
    op.create_table(
        "eval_datasets",
        sa.Column("id", ID, primary_key=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),  # own_posts | profile_facts | approved | claims | fabricated | injection | ideas
        _ts("frozen_at", nullable=True),
        _ts("created_at"),
        sa.UniqueConstraint("name", "version", name="uq_eval_datasets_name_version"),
    )
    op.create_table(
        "eval_examples",
        sa.Column("id", ID, primary_key=True),
        sa.Column("dataset_id", ID, sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("origin", sa.String(10), nullable=False),
        sa.Column("split", sa.String(5), nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("source_ref", sa.String(80)),  # e.g. source_items.id / drafts.id / profile_facts.id
        _ts("created_at"),
        sa.CheckConstraint("origin IN ('real','approved','synthetic')", name="ck_eval_examples_origin_valid"),
        sa.CheckConstraint("split IN ('train','dev','test')", name="ck_eval_examples_split_valid"),
    )
    op.create_table(
        "eval_labels",
        sa.Column("id", ID, primary_key=True),
        sa.Column("example_id", ID, sa.ForeignKey("eval_examples.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("labeller", sa.String(40), nullable=False),  # "human:vi", "construction"
        sa.Column("label", sa.JSON, nullable=False),
        _ts("created_at"),
    )
    op.create_table(
        "eval_runs",
        sa.Column("id", ID, primary_key=True),
        sa.Column("dataset_id", ID, sa.ForeignKey("eval_datasets.id"), nullable=False),
        sa.Column("split", sa.String(5), nullable=False),
        sa.Column("git_commit", sa.String(40), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("models", sa.JSON, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("accepted", sa.Boolean, nullable=False, server_default=sa.false()),
        _ts("started_at"),
        _ts("finished_at", nullable=True),
    )
    op.create_table(
        "eval_results",
        sa.Column("id", ID, primary_key=True),
        sa.Column("run_id", ID, sa.ForeignKey("eval_runs.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("example_id", ID, sa.ForeignKey("eval_examples.id"), nullable=False),
        sa.Column("metric", sa.String(40), nullable=False),
        sa.Column("value", sa.Float),
        sa.Column("detail", sa.JSON),
        sa.UniqueConstraint("run_id", "example_id", "metric", name="uq_eval_results_one"),
    )

    # --- column additions (batch mode for SQLite) ---
    with op.batch_alter_table("jobs") as b:
        b.add_column(sa.Column("idempotency_key", sa.String(120)))
        b.add_column(sa.Column("schedule_id", ID, sa.ForeignKey("schedules.id", name="fk_jobs_schedule_id_schedules")))
        b.create_index("uq_jobs_idempotency_key", ["idempotency_key"], unique=True)
    with op.batch_alter_table("sources") as b:
        b.add_column(sa.Column("tier", sa.Integer, nullable=False, server_default="3"))
        b.add_column(sa.Column("min_interval_s", sa.Integer, nullable=False, server_default="3600"))
        b.add_column(sa.Column("etag", sa.String(200)))
        b.add_column(sa.Column("last_modified", sa.String(100)))
        b.add_column(sa.Column("last_fetched_at", sa.DateTime()))
    with op.batch_alter_table("source_items") as b:
        b.add_column(sa.Column("origin", sa.String(10), nullable=False, server_default="fetched"))
        b.add_column(sa.Column("import_id", ID, sa.ForeignKey("imports.id", name="fk_source_items_import_id_imports")))
    with op.batch_alter_table("ideas") as b:
        b.add_column(sa.Column("topic_id", ID, sa.ForeignKey("topics.id", name="fk_ideas_topic_id_topics")))
        b.add_column(sa.Column("slot_key", sa.String(80)))
        b.create_index("uq_ideas_slot_key", ["slot_key"], unique=True)
    with op.batch_alter_table("drafts") as b:
        b.add_column(sa.Column("candidate_no", sa.Integer, nullable=False, server_default="1"))
        b.create_unique_constraint("uq_drafts_idea_writer_candidate", ["idea_id", "writer", "candidate_no"])
    with op.batch_alter_table("draft_versions") as b:
        b.add_column(sa.Column("prompt_version", sa.String(20)))
    with op.batch_alter_table("claim_checks") as b:
        b.add_column(sa.Column("confidence", sa.String(6)))
        b.add_column(sa.Column("source_tier", sa.Integer))
        b.add_column(sa.Column("checker_version", sa.String(20)))
    with op.batch_alter_table("llm_calls") as b:
        b.add_column(sa.Column("prompt_version", sa.String(20)))
        b.add_column(sa.Column("step", sa.String(40)))

    # --- full-text search (SQLite FTS5, external-content tables + sync triggers) ---
    op.execute("CREATE VIRTUAL TABLE source_items_fts USING fts5(text, content='source_items', content_rowid='rowid')")
    op.execute("CREATE VIRTUAL TABLE evidence_snippets_fts USING fts5(text, content='evidence_snippets', content_rowid='rowid')")
    for table in ("source_items", "evidence_snippets"):
        op.execute(f"""CREATE TRIGGER {table}_ai AFTER INSERT ON {table} BEGIN
            INSERT INTO {table}_fts(rowid, text) VALUES (new.rowid, new.text); END""")
        op.execute(f"""CREATE TRIGGER {table}_ad AFTER DELETE ON {table} BEGIN
            INSERT INTO {table}_fts({table}_fts, rowid, text) VALUES ('delete', old.rowid, old.text); END""")
        op.execute(f"""CREATE TRIGGER {table}_au AFTER UPDATE OF text ON {table} BEGIN
            INSERT INTO {table}_fts({table}_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
            INSERT INTO {table}_fts(rowid, text) VALUES (new.rowid, new.text); END""")


def downgrade() -> None:
    for table in ("source_items", "evidence_snippets"):
        for suffix in ("ai", "ad", "au"):
            op.execute(f"DROP TRIGGER IF EXISTS {table}_{suffix}")
        op.execute(f"DROP TABLE IF EXISTS {table}_fts")
    # column removals in reverse (batch mode), then drop new tables in dependency order:
    # eval_results, eval_runs, eval_labels, eval_examples, eval_datasets, run_steps,
    # (jobs.schedule_id/idempotency_key), schedules, claim_evidence, topic_items, topics,
    # evidence_snippets, source_fetches, profile_facts, (source_items.import_id), imports
    ...
```

The full downgrade is written out at implementation time and covered by the round-trip test that already exists for 0001.

## 4. Notes and open points

- FTS5 is part of the SQLite bundled with CPython on Windows; a startup check will verify it and fail visibly if missing.
- `claim_checks.evidence_ids` (JSON, Phase 1) is kept for old rows; new code writes `claim_evidence`.
- `evidence_snippets` stores the quoted span only, not whole articles; `source_items.text` stores the normalised article text (size-capped). Whether to keep full text or only snippets is decision **P2-D8**.
- Partial unique index on `run_steps` lets a failed attempt and a later successful attempt of the same step coexist, while guaranteeing a step is never "done" twice.
