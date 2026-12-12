"""Phase 1 schema (ARCHITECTURE §4.1). 20 tables, ULID primary keys, UTC timestamps.

Status and kind columns are plain strings constrained by CHECK constraints so the
allowed values are visible in the migration and enforced by SQLite.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from lgo.core.ids import new_id
from lgo.core.time import utcnow

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

ID = String(26)


def _in(column: str, values: tuple[str, ...], name: str | None = None) -> CheckConstraint:
    quoted = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({quoted})", name=name or f"{column}_valid")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {datetime: DateTime(timezone=False), dict: JSON, list: JSON}  # noqa: RUF012


class IdMixin:
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


# --- accounts and sources ---------------------------------------------------

ACCOUNT_ROLES = ("own", "reference", "watch")


class Account(IdMixin, Base):
    __tablename__ = "accounts"
    __table_args__ = (_in("role", ACCOUNT_ROLES),)

    handle: Mapped[str] = mapped_column(String(50), unique=True)
    role: Mapped[str] = mapped_column(String(16))
    notes: Mapped[str | None] = mapped_column(Text)


SOURCE_KINDS = ("rss", "hn", "github", "arxiv", "manual_import", "x_archive", "manual_note")


class Source(IdMixin, Base):
    __tablename__ = "sources"
    __table_args__ = (_in("kind", SOURCE_KINDS), _in("trust", ("trusted", "untrusted")))

    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(120))
    url: Mapped[str | None] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    trust: Mapped[str] = mapped_column(String(10), default="untrusted")
    # Phase 2
    tier: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    min_interval_s: Mapped[int] = mapped_column(Integer, default=3600, server_default="3600")
    etag: Mapped[str | None] = mapped_column(String(200))
    last_modified: Mapped[str | None] = mapped_column(String(100))
    last_fetched_at: Mapped[datetime | None]


class SourceItem(IdMixin, Base):
    __tablename__ = "source_items"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id"),
        Index(None, "content_hash"),
    )

    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    account_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id"))
    external_id: Mapped[str] = mapped_column(String(120))
    url: Mapped[str | None] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text)
    lang: Mapped[str | None] = mapped_column(String(8))
    published_at: Mapped[datetime | None]
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)
    untrusted: Mapped[bool] = mapped_column(Boolean, default=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    # Phase 2: where the item came from ("fetched", "imported", "pasted")
    origin: Mapped[str] = mapped_column(String(10), default="fetched", server_default="fetched")
    import_id: Mapped[str | None] = mapped_column(ForeignKey("imports.id"))


# --- content ---------------------------------------------------------------

IDEA_STATUSES = ("new", "queued", "drafted", "archived")


class Pillar(IdMixin, Base):
    __tablename__ = "pillars"

    key: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text)
    target_share: Mapped[float | None]  # assumption only; never a quota


class Idea(IdMixin, Base):
    __tablename__ = "ideas"
    __table_args__ = (_in("status", IDEA_STATUSES), _in("origin", ("manual", "agent")))

    pillar_id: Mapped[str | None] = mapped_column(ForeignKey("pillars.id"))
    origin: Mapped[str] = mapped_column(String(10), default="manual")
    text: Mapped[str] = mapped_column(Text)
    angle: Mapped[str | None] = mapped_column(Text)
    needs_evidence: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(10), default="new", index=True)
    # Phase 2
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"))
    slot_key: Mapped[str | None] = mapped_column(String(80), unique=True)
    niche_id: Mapped[str | None] = mapped_column(ForeignKey("niches.id"))
    experiment_id: Mapped[str | None] = mapped_column(ForeignKey("experiments.id"))


DRAFT_STATUSES = (
    "demo",
    "drafting",
    "candidates",
    "edited",
    "checked",
    "needs_changes",
    "in_review",
    "approved",
    "rejected",
    "ready_to_post",
    "published",
    "expired",
)


class Draft(IdMixin, Base):
    __tablename__ = "drafts"
    __table_args__ = (
        _in("status", DRAFT_STATUSES),
        UniqueConstraint("idea_id", "writer", "candidate_no"),
    )

    idea_id: Mapped[str] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    writer: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), index=True)
    candidate_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    niche_id: Mapped[str | None] = mapped_column(ForeignKey("niches.id"), index=True)
    experiment_id: Mapped[str | None] = mapped_column(ForeignKey("experiments.id"), index=True)


class DraftVersion(IdMixin, Base):
    __tablename__ = "draft_versions"
    __table_args__ = (UniqueConstraint("draft_id", "seq"),)

    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("draft_versions.id"))
    author: Mapped[str] = mapped_column(String(40))  # "agent:<name>", "provider:<name>" or "human"
    text: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict | None]  # validated structured output, stored as data only
    char_count: Mapped[int] = mapped_column(Integer)
    llm_call_id: Mapped[str | None] = mapped_column(ForeignKey("llm_calls.id"))
    prompt_version: Mapped[str | None] = mapped_column(String(20))


CLAIM_KINDS = ("number", "fact", "news", "opinion")
CLAIM_VERDICTS = ("supported", "unsupported", "unverifiable", "contradicted")


class Claim(IdMixin, Base):
    __tablename__ = "claims"
    __table_args__ = (_in("kind", CLAIM_KINDS),)

    version_id: Mapped[str] = mapped_column(
        ForeignKey("draft_versions.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(10))


class ClaimCheck(IdMixin, Base):
    __tablename__ = "claim_checks"
    __table_args__ = (_in("verdict", CLAIM_VERDICTS),)

    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"), index=True)
    verdict: Mapped[str] = mapped_column(String(14))
    evidence_ids: Mapped[list] = mapped_column(
        default=list
    )  # Phase 1 rows; new code uses claim_evidence
    method: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[str | None] = mapped_column(String(6))
    source_tier: Mapped[int | None] = mapped_column(Integer)
    checker_version: Mapped[str | None] = mapped_column(String(20))


class Review(IdMixin, Base):
    __tablename__ = "reviews"
    __table_args__ = (_in("verdict", ("pass", "warn", "fail")),)

    version_id: Mapped[str] = mapped_column(
        ForeignKey("draft_versions.id", ondelete="CASCADE"), index=True
    )
    reviewer: Mapped[str] = mapped_column(String(40))
    scores: Mapped[dict] = mapped_column(default=dict)
    verdict: Mapped[str] = mapped_column(String(4))
    reasons: Mapped[str | None] = mapped_column(Text)


class Approval(IdMixin, Base):
    """Human decisions only. No code path sets these from model output."""

    __tablename__ = "approvals"
    __table_args__ = (_in("decision", ("approve", "reject")),)

    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), unique=True)
    decision: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(String(40), default="human")


class Publication(IdMixin, Base):
    """Manually recorded by the human after posting by hand. LGO never posts."""

    __tablename__ = "publications"

    draft_id: Mapped[str | None] = mapped_column(ForeignKey("drafts.id"), unique=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    final_text: Mapped[str] = mapped_column(Text)
    post_url: Mapped[str | None] = mapped_column(String(300))
    posted_at: Mapped[datetime | None] = mapped_column(index=True)
    # Phase 2.3: set by a human if a published post turned out inaccurate or misleading;
    # such posts never count as successes for the optimiser.
    quality_flag: Mapped[str | None] = mapped_column(String(12))
    package_id: Mapped[str | None] = mapped_column(ForeignKey("content_packages.id"))


# --- provider ledger and budgets -------------------------------------------

LLM_CALL_STATUSES = ("ok", "error", "rejected_budget", "rejected_disabled", "invalid_output")


class LLMCall(IdMixin, Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        _in("status", LLM_CALL_STATUSES),
        Index(None, "provider", "created_at"),
    )

    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"), index=True)
    provider: Mapped[str] = mapped_column(String(40))
    provider_kind: Mapped[str] = mapped_column(String(8))
    model: Mapped[str] = mapped_column(String(120))
    task: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20))
    error_kind: Mapped[str | None] = mapped_column(String(60))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    schema_ok: Mapped[bool | None] = mapped_column(Boolean)
    prompt_fingerprint: Mapped[str] = mapped_column(String(16))
    prompt_chars: Mapped[int] = mapped_column(Integer)
    output_chars: Mapped[int | None] = mapped_column(Integer)
    transmitted: Mapped[bool] = mapped_column(Boolean, default=False)
    prompt_version: Mapped[str | None] = mapped_column(String(20))
    step: Mapped[str | None] = mapped_column(String(40))


class Budget(IdMixin, Base):
    __tablename__ = "budgets"
    __table_args__ = (
        UniqueConstraint("scope", "period"),
        _in("period", ("day", "month")),
    )

    scope: Mapped[str] = mapped_column(String(40))  # "cloud" or a provider name
    period: Mapped[str] = mapped_column(String(5))
    limit_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")


# --- jobs, runs, audit -----------------------------------------------------

JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")


class Job(IdMixin, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        _in("status", JOB_STATUSES),
        Index(None, "status", "run_after"),
    )

    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(10), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    # Phase 2.7: lower runs first
    priority: Mapped[int] = mapped_column(Integer, default=50, server_default="50")
    run_after: Mapped[datetime] = mapped_column(default=utcnow)
    lease_owner: Mapped[str | None] = mapped_column(String(40))
    lease_until: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None]
    # Phase 2: same key => same logical job (schedules, retries); enqueue is a no-op on conflict
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    schedule_id: Mapped[str | None] = mapped_column(ForeignKey("schedules.id"))


class Run(IdMixin, Base):
    __tablename__ = "runs"
    __table_args__ = (_in("status", ("running", "succeeded", "failed")),)

    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    pipeline: Mapped[str] = mapped_column(String(40))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(10), default="running")
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    output_ref: Mapped[str | None] = mapped_column(String(60))


class AuditLog(IdMixin, Base):
    __tablename__ = "audit_log"

    actor: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str | None] = mapped_column(String(80))
    detail: Mapped[dict] = mapped_column(default=dict)


# --- memory and voice ------------------------------------------------------


class MemoryNote(IdMixin, Base):
    __tablename__ = "memory_notes"
    __table_args__ = (_in("kind", ("decision", "lesson", "preference", "fact")),)

    kind: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    source_ref: Mapped[str | None] = mapped_column(String(120))
    expires_at: Mapped[datetime | None]


class VoiceProfile(IdMixin, Base):
    __tablename__ = "voice_profile"

    version: Mapped[int] = mapped_column(Integer, unique=True)
    rules: Mapped[dict] = mapped_column(default=dict)
    examples: Mapped[list] = mapped_column(default=list)
    banned_phrases: Mapped[list] = mapped_column(default=list)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)


class BrandRule(IdMixin, Base):
    __tablename__ = "brand_rules"
    __table_args__ = (
        _in("kind", ("regex", "list", "llm_rubric")),
        _in("severity", ("fail", "warn")),
    )

    key: Mapped[str] = mapped_column(String(60), unique=True)
    kind: Mapped[str] = mapped_column(String(10))
    pattern: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(4))
    rationale: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


# --- Phase 2: imports, profile facts, research provenance ------------------

IMPORT_KINDS = ("x_archive", "pasted_posts", "approved", "reference", "manual_source")


class Import(IdMixin, Base):
    """One row per imported file or paste.

    Uniqueness is per (kind, content_hash): re-importing the same file as the same
    kind is a no-op, but the same text imported as a different kind (e.g. pasted as
    own posts and as reference) keeps both records.
    """

    __tablename__ = "imports"
    __table_args__ = (
        _in("kind", IMPORT_KINDS),
        UniqueConstraint("kind", "content_hash"),
    )

    kind: Mapped[str] = mapped_column(String(20))
    file_name: Mapped[str | None] = mapped_column(String(200))
    content_hash: Mapped[str] = mapped_column(String(64))
    row_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    actor: Mapped[str] = mapped_column(String(40), default="human")


PROFILE_FACT_KINDS = (
    "project",
    "role",
    "skill",
    "education",
    "location",
    "opinion",
    "preference",
    "off_limits",
)


class ProfileFact(IdMixin, Base):
    """A statement about Lokesh that vi entered. Only verified facts can back first-person text."""

    __tablename__ = "profile_facts"
    __table_args__ = (_in("kind", PROFILE_FACT_KINDS),)

    kind: Mapped[str] = mapped_column(String(12))
    text: Mapped[str] = mapped_column(Text)
    public_ok: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    verified_at: Mapped[datetime | None]
    verified_by: Mapped[str | None] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(Text)
    superseded_by: Mapped[str | None] = mapped_column(ForeignKey("profile_facts.id"))


class SourceFetch(IdMixin, Base):
    __tablename__ = "source_fetches"

    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    url: Mapped[str] = mapped_column(String(500))
    final_url: Mapped[str | None] = mapped_column(String(500))
    resolved_ip: Mapped[str | None] = mapped_column(String(45))
    status_code: Mapped[int | None] = mapped_column(Integer)
    bytes: Mapped[int | None] = mapped_column(Integer)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    error_kind: Mapped[str | None] = mapped_column(String(40))
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]


class EvidenceSnippet(IdMixin, Base):
    """An exact span of a source item. Valid only if item.text[start:end] == text."""

    __tablename__ = "evidence_snippets"
    __table_args__ = (
        UniqueConstraint("source_item_id", "start", "end"),
        CheckConstraint('"start" >= 0 AND "end" > "start"', name="span_valid"),
    )

    source_item_id: Mapped[str] = mapped_column(
        ForeignKey("source_items.id", ondelete="CASCADE"), index=True
    )
    start: Mapped[int] = mapped_column(Integer)
    end: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)


TOPIC_STATUSES = ("new", "used", "dismissed", "expired")


class Topic(IdMixin, Base):
    __tablename__ = "topics"
    __table_args__ = (_in("status", TOPIC_STATUSES),)

    title: Mapped[str] = mapped_column(String(200))
    summary: Mapped[str | None] = mapped_column(Text)
    pillar_id: Mapped[str | None] = mapped_column(ForeignKey("pillars.id"))
    score: Mapped[float | None]
    status: Mapped[str] = mapped_column(String(10), default="new", server_default="new")
    slot_key: Mapped[str | None] = mapped_column(String(80), unique=True)
    expires_at: Mapped[datetime | None]
    niche_id: Mapped[str | None] = mapped_column(ForeignKey("niches.id"), index=True)
    experiment_id: Mapped[str | None] = mapped_column(ForeignKey("experiments.id"), index=True)


class TopicItem(Base):
    __tablename__ = "topic_items"

    topic_id: Mapped[str] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True
    )
    source_item_id: Mapped[str] = mapped_column(
        ForeignKey("source_items.id", ondelete="CASCADE"), primary_key=True
    )


class ClaimEvidence(IdMixin, Base):
    """Links a claim to exactly one snippet or one profile fact, with a verbatim quote."""

    __tablename__ = "claim_evidence"
    __table_args__ = (
        CheckConstraint(
            "(snippet_id IS NOT NULL) + (profile_fact_id IS NOT NULL) = 1",
            name="exactly_one_ref",
        ),
    )

    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"), index=True)
    snippet_id: Mapped[str | None] = mapped_column(ForeignKey("evidence_snippets.id"))
    profile_fact_id: Mapped[str | None] = mapped_column(ForeignKey("profile_facts.id"))
    quote: Mapped[str] = mapped_column(Text)


# --- Phase 2: scheduling and step checkpoints -------------------------------


class Schedule(IdMixin, Base):
    __tablename__ = "schedules"
    __table_args__ = (
        CheckConstraint(
            "(interval_minutes IS NOT NULL) + (daily_at_ist IS NOT NULL) = 1",
            name="one_timing",
        ),
        CheckConstraint("interval_minutes IS NULL OR interval_minutes >= 30", name="min_interval"),
        CheckConstraint("daily_cap BETWEEN 0 AND 50", name="cap_range"),
    )

    name: Mapped[str] = mapped_column(String(60), unique=True)
    job_kind: Mapped[str] = mapped_column(String(40))
    interval_minutes: Mapped[int | None] = mapped_column(Integer)
    daily_at_ist: Mapped[str | None] = mapped_column(String(5))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    daily_cap: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    last_slot: Mapped[str | None] = mapped_column(String(40))
    # Phase 2.4
    days_of_week: Mapped[str] = mapped_column(
        String(30),
        default="mon,tue,wed,thu,fri,sat,sun",
        server_default="mon,tue,wed,thu,fri,sat,sun",
    )
    heartbeat_at: Mapped[datetime | None]  # last time the Windows trigger ran `lgo tick`
    last_success_at: Mapped[datetime | None]
    last_status: Mapped[str | None] = mapped_column(String(12))
    last_error: Mapped[str | None] = mapped_column(Text)


class RunStep(IdMixin, Base):
    """Checkpoint per pipeline step. A step can be 'done' at most once per job."""

    __tablename__ = "run_steps"
    __table_args__ = (
        _in("status", ("running", "done", "failed")),
        Index(
            "uq_run_steps_done_per_job",
            "job_id",
            "step",
            unique=True,
            sqlite_where=text("status = 'done'"),
        ),
    )

    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"))
    step: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(10))
    output_ref: Mapped[str | None] = mapped_column(String(80))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]


# --- Phase 2: evaluation ------------------------------------------------------

EVAL_DATASET_KINDS = (
    "own_posts",
    "profile_facts",
    "approved",
    "claims",
    "fabricated",
    "injection",
    "ideas",
)


class EvalDataset(IdMixin, Base):
    __tablename__ = "eval_datasets"
    __table_args__ = (
        UniqueConstraint("name", "version"),
        _in("kind", EVAL_DATASET_KINDS),
    )

    name: Mapped[str] = mapped_column(String(60))
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))
    frozen_at: Mapped[datetime | None]


class EvalExample(IdMixin, Base):
    __tablename__ = "eval_examples"
    __table_args__ = (
        _in("origin", ("real", "approved", "synthetic")),
        _in("split", ("train", "dev", "test")),
    )

    dataset_id: Mapped[str] = mapped_column(
        ForeignKey("eval_datasets.id", ondelete="CASCADE"), index=True
    )
    origin: Mapped[str] = mapped_column(String(10))
    split: Mapped[str] = mapped_column(String(5))
    payload: Mapped[dict]
    source_ref: Mapped[str | None] = mapped_column(String(80))


class EvalLabel(IdMixin, Base):
    __tablename__ = "eval_labels"

    example_id: Mapped[str] = mapped_column(
        ForeignKey("eval_examples.id", ondelete="CASCADE"), index=True
    )
    labeller: Mapped[str] = mapped_column(String(40))  # "human:vi" or "construction"
    label: Mapped[dict]


class EvalRun(IdMixin, Base):
    __tablename__ = "eval_runs"
    __table_args__ = (_in("status", ("running", "succeeded", "failed")),)

    dataset_id: Mapped[str] = mapped_column(ForeignKey("eval_datasets.id"))
    split: Mapped[str] = mapped_column(String(5))
    git_commit: Mapped[str] = mapped_column(String(40))
    config_hash: Mapped[str] = mapped_column(String(64))
    models: Mapped[dict]
    status: Mapped[str] = mapped_column(String(10), default="running")
    accepted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]


class EvalResult(IdMixin, Base):
    __tablename__ = "eval_results"
    __table_args__ = (UniqueConstraint("run_id", "example_id", "metric"),)

    run_id: Mapped[str] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True)
    example_id: Mapped[str] = mapped_column(ForeignKey("eval_examples.id"))
    metric: Mapped[str] = mapped_column(String(40))
    value: Mapped[float | None]
    detail: Mapped[dict | None]


# --- Phase 2.2: niches, experiments, manual performance -----------------------

NICHE_STATUSES = ("active", "paused", "archived")


class Niche(IdMixin, Base):
    """An experimental positioning profile, edited by the owner in the dashboard."""

    __tablename__ = "niches"
    __table_args__ = (_in("status", NICHE_STATUSES),)

    name: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    audience: Mapped[str] = mapped_column(Text, default="")
    core_topics: Mapped[list] = mapped_column(default=list)
    keywords: Mapped[list] = mapped_column(default=list)
    tone: Mapped[str] = mapped_column(Text, default="")
    formats: Mapped[list] = mapped_column(default=list)
    excluded_topics: Mapped[list] = mapped_column(default=list)
    source_keys: Mapped[list] = mapped_column(default=list)
    instructions: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="active", server_default="active")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


EXPERIMENT_STATUSES = ("active", "paused", "completed")


class Experiment(IdMixin, Base):
    __tablename__ = "experiments"
    __table_args__ = (
        _in("status", EXPERIMENT_STATUSES),
        CheckConstraint("drafts_per_niche BETWEEN 1 AND 100", name="drafts_range"),
        CheckConstraint("end_date >= start_date", name="date_order"),
    )

    name: Mapped[str] = mapped_column(String(100), unique=True)
    drafts_per_niche: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD, IST calendar day
    end_date: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), default="active", server_default="active")
    notes: Mapped[str | None] = mapped_column(Text)


class ExperimentNiche(Base):
    __tablename__ = "experiment_niches"

    experiment_id: Mapped[str] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True
    )
    niche_id: Mapped[str] = mapped_column(ForeignKey("niches.id"), primary_key=True)


class PostMetric(IdMixin, Base):
    """Numbers the owner copied by hand from X analytics. NULL means 'not entered', never 0."""

    __tablename__ = "post_metrics"
    __table_args__ = (
        CheckConstraint(
            "coalesce(impressions,0) >= 0 AND coalesce(likes,0) >= 0 AND coalesce(replies,0) >= 0"
            " AND coalesce(reposts,0) >= 0 AND coalesce(bookmarks,0) >= 0"
            " AND coalesce(profile_visits,0) >= 0 AND coalesce(follows,0) >= 0",
            name="non_negative",
        ),
    )

    publication_id: Mapped[str] = mapped_column(
        ForeignKey("publications.id", ondelete="CASCADE"), index=True
    )
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    impressions: Mapped[int | None] = mapped_column(Integer)
    likes: Mapped[int | None] = mapped_column(Integer)
    replies: Mapped[int | None] = mapped_column(Integer)
    reposts: Mapped[int | None] = mapped_column(Integer)
    bookmarks: Mapped[int | None] = mapped_column(Integer)
    profile_visits: Mapped[int | None] = mapped_column(Integer)
    follows: Mapped[int | None] = mapped_column(Integer)
    entered_by: Mapped[str] = mapped_column(String(40), default="human")
    # Phase 2.3 (all optional, NULL = not entered)
    link_clicks: Mapped[int | None] = mapped_column(Integer)
    conversions: Mapped[int | None] = mapped_column(Integer)
    revenue_minor: Mapped[int | None] = mapped_column(Integer)  # paise
    # Phase 2.7: where the numbers came from and which are missing
    source: Mapped[str] = mapped_column(String(40), default="manual", server_default="manual")
    missing: Mapped[list] = mapped_column(default=list, server_default="[]")


PHASE22_TABLES = frozenset({"niches", "experiments", "experiment_niches", "post_metrics"})


# --- Phase 2.3: content packages, creative studio, strategy, monetisation --------

CONTENT_FORMATS = (
    "single_post",
    "thread",
    "news_update",
    "paper_breakdown",
    "tool_review",
    "tutorial",
    "analysis",
    "infographic",
    "comparison_graphic",
    "diagram",
    "video_script",
    "video_storyboard",
    "resource_collection",
    "build_update",
    "discussion",
    # Phase 2.5
    "release_graphic",
    "research_explainer",
    "data_visualisation",
    "educational_illustration",
    "quote_card",
    "carousel",
    "explainer_video",
    "product_demo",
    "screen_recording",
)
PACKAGE_STATUSES = (
    "planned",
    "saved_for_later",
    "rejected_by_planner",
    "in_review",
    "approved",
    "awaiting_assets",
    "ready",
    "published",
    "rejected",
)
OBJECTIVES = (
    "awareness",
    "engagement",
    "education",
    "conversation",
    "lead_generation",
    "community",
)


class ContentPackage(IdMixin, Base):
    """The unit of work: one content opportunity with everything needed to review and post it."""

    __tablename__ = "content_packages"
    __table_args__ = (
        _in("status", PACKAGE_STATUSES),
        _in("format", CONTENT_FORMATS),
        Index(None, "status", "created_at"),
    )

    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), unique=True)
    idea_id: Mapped[str | None] = mapped_column(ForeignKey("ideas.id"))
    niche_id: Mapped[str | None] = mapped_column(ForeignKey("niches.id"), index=True)
    experiment_id: Mapped[str | None] = mapped_column(ForeignKey("experiments.id"))
    strategy_version_id: Mapped[str | None] = mapped_column(ForeignKey("strategy_versions.id"))
    title: Mapped[str] = mapped_column(String(200))
    evidence_level: Mapped[str | None] = mapped_column(String(8))  # of the source when drafted
    pillar: Mapped[str | None] = mapped_column(String(120))
    audience: Mapped[str | None] = mapped_column(Text)
    objective: Mapped[str | None] = mapped_column(String(20))
    format: Mapped[str] = mapped_column(String(24))
    format_reason: Mapped[str | None] = mapped_column(Text)
    why_it_matters: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="planned")
    hook_type: Mapped[str | None] = mapped_column(String(20))
    primary_draft_id: Mapped[str | None] = mapped_column(ForeignKey("drafts.id"))
    thread: Mapped[list] = mapped_column(default=list)  # extra posts after the first, in order
    body: Mapped[dict] = mapped_column(default=dict)  # format-specific text (script, list items)
    cta: Mapped[str | None] = mapped_column(String(280))
    needs_asset: Mapped[bool] = mapped_column(Boolean, default=False)
    asset_reason: Mapped[str | None] = mapped_column(Text)
    quality: Mapped[dict] = mapped_column(default=dict)
    has_source_link: Mapped[bool] = mapped_column(Boolean, default=False)
    suggested_time: Mapped[datetime | None]
    monetisation_id: Mapped[str | None] = mapped_column(ForeignKey("monetisation_opportunities.id"))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


BRIEF_KINDS = (
    "image",
    "infographic",
    "chart",
    "diagram",
    "comparison",
    "video_script",
    "storyboard",
    "thumbnail",
    # Phase 2.5
    "release_card",
    "research_visual",
    "illustration",
    "quote_card",
    "carousel",
    "explainer_video",
    "demo_video",
    "screen_recording",
)
ASSET_TYPES = ("image", "animated_image", "video")
ASSET_STATUSES = ("pending", "approved", "rejected", "replaced")


class CreativeBrief(IdMixin, Base):
    __tablename__ = "creative_briefs"
    __table_args__ = (
        _in("kind", BRIEF_KINDS),
        _in("status", ("draft", "handed_off", "asset_attached", "discarded")),
    )

    package_id: Mapped[str] = mapped_column(
        ForeignKey("content_packages.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    spec: Mapped[dict] = mapped_column(default=dict)
    facts_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    provider_hint: Mapped[str | None] = mapped_column(String(40))


class CreativeAsset(IdMixin, Base):
    """One uploaded file. Versions count up per brief and slot (carousel slide or 0); a version
    is used in a package only after a person approved it."""

    __tablename__ = "creative_assets"
    __table_args__ = (
        _in("asset_type", ASSET_TYPES),
        _in("status", ASSET_STATUSES),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    package_id: Mapped[str] = mapped_column(
        ForeignKey("content_packages.id", ondelete="CASCADE"), index=True
    )
    brief_id: Mapped[str | None] = mapped_column(ForeignKey("creative_briefs.id"))
    provider: Mapped[str] = mapped_column(String(40))  # "manual" or a configured provider name
    generation_settings: Mapped[dict] = mapped_column(default=dict)
    file_path: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(64))
    mime: Mapped[str] = mapped_column(String(40))
    bytes: Mapped[int] = mapped_column(Integer)
    alt_text: Mapped[str | None] = mapped_column(Text)
    # Phase 2.5
    asset_type: Mapped[str] = mapped_column(String(16), default="image", server_default="image")
    slot: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    checks: Mapped[dict] = mapped_column(default=dict, server_default="{}")  # automatic checks
    review: Mapped[dict] = mapped_column(default=dict, server_default="{}")  # human checklist
    reviewed_at: Mapped[datetime | None]


STRATEGY_STATUSES = ("active", "superseded", "rolled_back")


class StrategyVersion(IdMixin, Base):
    """One version of the content strategy. Exactly one is active at a time."""

    __tablename__ = "strategy_versions"
    __table_args__ = (
        _in("status", STRATEGY_STATUSES),
        _in("origin", ("seed", "optimiser", "human", "rollback")),
        Index(
            "uq_strategy_versions_one_active",
            "status",
            unique=True,
            sqlite_where=text("status = 'active'"),
        ),
    )

    version: Mapped[int] = mapped_column(Integer, unique=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("strategy_versions.id"))
    status: Mapped[str] = mapped_column(String(12))
    origin: Mapped[str] = mapped_column(String(10))
    params: Mapped[dict] = mapped_column(default=dict)
    rationale: Mapped[list] = mapped_column(default=list)
    evaluation: Mapped[dict] = mapped_column(default=dict)
    activated_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


EVALUATION_CONCLUSIONS = (
    "insufficient_data",
    "editorial_only",
    "no_clear_change",
    "improved",
    "worse",
)


class StrategyEvaluation(IdMixin, Base):
    """What one strategy version changed, what was expected and what was observed."""

    __tablename__ = "strategy_evaluations"
    __table_args__ = (_in("conclusion", EVALUATION_CONCLUSIONS),)

    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="CASCADE"), unique=True
    )
    changes: Mapped[list] = mapped_column(default=list)
    reasons: Mapped[list] = mapped_column(default=list)
    evidence: Mapped[dict] = mapped_column(default=dict)  # counts when the version was made
    expected: Mapped[str] = mapped_column(Text, default="")
    reviews_n: Mapped[int] = mapped_column(Integer, default=0)
    published_n: Mapped[int] = mapped_column(Integer, default=0)
    performance_n: Mapped[int] = mapped_column(Integer, default=0)
    commercial_n: Mapped[int] = mapped_column(Integer, default=0)
    observed: Mapped[dict] = mapped_column(default=dict)
    conclusion: Mapped[str] = mapped_column(String(20), default="insufficient_data")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


PHASE25_TABLES = frozenset({"strategy_evaluations"})

REC_KINDS = ("archive_niche", "positioning_change", "voice_change", "spend", "connect_provider")


class StrategyRecommendation(IdMixin, Base):
    """Changes the optimiser may suggest but never apply on its own."""

    __tablename__ = "strategy_recommendations"
    __table_args__ = (
        _in("kind", REC_KINDS),
        _in("status", ("pending", "approved", "dismissed")),
        UniqueConstraint("kind", "target_id", "status"),
    )

    kind: Mapped[str] = mapped_column(String(20))
    target_id: Mapped[str | None] = mapped_column(String(26))
    title: Mapped[str] = mapped_column(String(200))
    rationale: Mapped[dict] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    decided_at: Mapped[datetime | None]


MONETISATION_KINDS = ("affiliate", "sponsorship", "service", "digital_product", "lead_generation")


class MonetisationOpportunity(IdMixin, Base):
    __tablename__ = "monetisation_opportunities"
    __table_args__ = (
        _in("kind", MONETISATION_KINDS),
        _in("status", ("idea", "evaluating", "active", "closed")),
    )

    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    niche_id: Mapped[str | None] = mapped_column(ForeignKey("niches.id"))
    partner: Mapped[str | None] = mapped_column(String(120))
    disclosure: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="idea")


# --- Phase 2.4: run lock, research metadata, editorial plans ----------------------


class AppLock(Base):
    """A named lock so two processes never run the pipeline (and the GPU) at the same time."""

    __tablename__ = "app_locks"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner: Mapped[str] = mapped_column(String(60))
    acquired_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime]


EVIDENCE_LEVELS = ("headline", "summary", "article")


class SourceItemMeta(IdMixin, Base):
    """Research enrichment for one source item (kept separate so source_items, which has
    FTS triggers, never needs a table rebuild)."""

    __tablename__ = "source_item_meta"
    __table_args__ = (
        _in("evidence_level", EVIDENCE_LEVELS),
        _in("signal", ("release", "research", "tool", "discussion", "other")),
        _in("article_status", ("none", "fetched", "skipped", "failed")),
        Index(None, "story_key"),
        Index(None, "rank_score"),
    )

    item_id: Mapped[str] = mapped_column(
        ForeignKey("source_items.id", ondelete="CASCADE"), unique=True
    )
    article_url: Mapped[str | None] = mapped_column(String(500))
    article_status: Mapped[str] = mapped_column(String(8), default="none")
    article_note: Mapped[str | None] = mapped_column(String(200))
    article_text: Mapped[str | None] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(String(120))
    published_at: Mapped[datetime | None]
    evidence_level: Mapped[str] = mapped_column(String(8))
    story_key: Mapped[str] = mapped_column(String(64))
    duplicate_of: Mapped[str | None] = mapped_column(ForeignKey("source_items.id"))
    signal: Mapped[str] = mapped_column(String(10), default="other")
    relevance: Mapped[float] = mapped_column(default=0.0)
    timeliness: Mapped[float] = mapped_column(default=0.0)
    evidence_quality: Mapped[float] = mapped_column(default=0.0)
    rank_score: Mapped[float] = mapped_column(default=0.0)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class EditorialPlan(IdMixin, Base):
    __tablename__ = "editorial_plans"

    plan_date: Mapped[str] = mapped_column(String(10), unique=True)  # IST date
    plan: Mapped[dict] = mapped_column(default=dict)
    rationale: Mapped[str | None] = mapped_column(Text)
    llm_call_id: Mapped[str | None] = mapped_column(ForeignKey("llm_calls.id"))


# --- Phase 2.7: autonomous operator -----------------------------------------------


class AutopilotDecision(IdMixin, Base):
    """An automatic editorial decision. Kept apart from `approvals`, which stay human only,
    so the optimiser never learns from its own decisions."""

    __tablename__ = "autopilot_decisions"
    __table_args__ = (
        _in("decision", ("accept", "reject", "hold")),
        _in("mode", ("shadow", "auto")),
    )

    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), unique=True)
    decision: Mapped[str] = mapped_column(String(8))
    mode: Mapped[str] = mapped_column(String(8))
    policy: Mapped[str] = mapped_column(String(20))
    reasons: Mapped[list] = mapped_column(default=list)
    facts: Mapped[dict] = mapped_column(default=dict)
    llm_call_id: Mapped[str | None] = mapped_column(ForeignKey("llm_calls.id"))


PUBLISH_STATUSES = ("queued", "exported", "scheduled", "published", "failed", "cancelled")


class PublishItem(IdMixin, Base):
    """One accepted item on its way out. Unique per draft, so it can never go out twice."""

    __tablename__ = "publish_items"
    __table_args__ = (
        _in("status", PUBLISH_STATUSES),
        Index(None, "status", "scheduled_at"),
        UniqueConstraint("scheduled_at"),
    )

    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id"), unique=True)
    package_id: Mapped[str | None] = mapped_column(ForeignKey("content_packages.id"))
    posts: Mapped[list] = mapped_column(default=list)  # text snapshot, in order
    text_hash: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="queued")
    scheduled_at: Mapped[datetime]
    window: Mapped[str] = mapped_column(String(10))
    provider: Mapped[str | None] = mapped_column(String(20))
    exported_at: Mapped[datetime | None]
    external_id: Mapped[str | None] = mapped_column(String(120))
    post_url: Mapped[str | None] = mapped_column(String(300))
    error: Mapped[str | None] = mapped_column(String(300))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AccountMetric(IdMixin, Base):
    """Account totals for one day as reported by one source. NULL = not reported, never 0."""

    __tablename__ = "account_metrics"
    __table_args__ = (UniqueConstraint("day", "source", "captured_at"),)

    day: Mapped[str] = mapped_column(String(10), index=True)
    source: Mapped[str] = mapped_column(String(40))
    captured_at: Mapped[datetime]
    impressions: Mapped[int | None] = mapped_column(Integer)
    engagements: Mapped[int | None] = mapped_column(Integer)
    profile_visits: Mapped[int | None] = mapped_column(Integer)
    new_follows: Mapped[int | None] = mapped_column(Integer)
    unfollows: Mapped[int | None] = mapped_column(Integer)
    followers: Mapped[int | None] = mapped_column(Integer)
    missing: Mapped[list] = mapped_column(default=list)
    file_sha256: Mapped[str] = mapped_column(String(64))


class ContentTest(IdMixin, Base):
    """A controlled comparison of two fixed options."""

    __tablename__ = "content_tests"
    __table_args__ = (
        _in("status", ("active", "concluded", "stopped")),
        UniqueConstraint("dimension", "status", "started_at"),
    )

    dimension: Mapped[str] = mapped_column(String(20))
    arms: Mapped[list] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(String(10), default="active")
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    ended_at: Mapped[datetime | None]
    winner: Mapped[str | None] = mapped_column(String(20))
    result: Mapped[dict] = mapped_column(default=dict)


class TestAssignment(IdMixin, Base):
    __tablename__ = "test_assignments"
    __test__ = False  # not a pytest class
    __table_args__ = (UniqueConstraint("test_id", "unit_id"),)

    test_id: Mapped[str] = mapped_column(ForeignKey("content_tests.id", ondelete="CASCADE"))
    unit_id: Mapped[str] = mapped_column(String(26), index=True)  # topic, or publish item
    arm: Mapped[str] = mapped_column(String(20))


class Alert(IdMixin, Base):
    __tablename__ = "alerts"
    __table_args__ = (_in("severity", ("info", "warning", "critical")),)

    key: Mapped[str] = mapped_column(String(60), unique=True)
    severity: Mapped[str] = mapped_column(String(8))
    message: Mapped[str] = mapped_column(Text)
    count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen: Mapped[datetime] = mapped_column(default=utcnow)
    resolved_at: Mapped[datetime | None]


PHASE27_TABLES = frozenset(
    {
        "autopilot_decisions",
        "publish_items",
        "account_metrics",
        "content_tests",
        "test_assignments",
        "alerts",
    }
)

PHASE24_TABLES = frozenset({"app_locks", "source_item_meta", "editorial_plans"})


PHASE23_TABLES = frozenset(
    {
        "content_packages",
        "creative_briefs",
        "creative_assets",
        "strategy_versions",
        "strategy_recommendations",
        "monetisation_opportunities",
    }
)


PHASE2_TABLES = frozenset(
    {
        "imports",
        "profile_facts",
        "source_fetches",
        "evidence_snippets",
        "topics",
        "topic_items",
        "claim_evidence",
        "schedules",
        "run_steps",
        "eval_datasets",
        "eval_examples",
        "eval_labels",
        "eval_runs",
        "eval_results",
    }
)

FTS_TABLES = ("source_items_fts", "evidence_snippets_fts")


def is_fts_object(name: str | None) -> bool:
    """FTS5 virtual tables and their shadow tables (…_fts, …_fts_data, …_fts_idx, …)."""
    return bool(name) and any(name == t or name.startswith(f"{t}_") for t in FTS_TABLES)  # type: ignore[union-attr]


PHASE1_TABLES = frozenset(
    {
        "accounts",
        "sources",
        "source_items",
        "ideas",
        "drafts",
        "draft_versions",
        "claims",
        "claim_checks",
        "reviews",
        "approvals",
        "publications",
        "llm_calls",
        "budgets",
        "jobs",
        "runs",
        "audit_log",
        "memory_notes",
        "voice_profile",
        "brand_rules",
        "pillars",
    }
)
