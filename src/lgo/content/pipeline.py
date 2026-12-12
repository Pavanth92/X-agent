"""Content pipeline: research → topics → 5 candidates per topic → independent evaluation →
best candidates into the review queue.

One job, plain steps, no free-running agents. Every model call goes through the router
(ledger, ₹0 cloud gate). Nothing is published; the last state is `in_review`, and only a
human can approve or reject.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from lgo.content.editor import (
    EDITOR_VERSION,
    EditOutcome,
    FactRecheck,
    Revision,
    assess,
    editor_request,
    recheck_request,
)
from lgo.content.evaluate import Evaluation, apply_judge, deterministic_checks
from lgo.content.evaluate import select as pick_best
from lgo.content.packages import (
    THREAD_FORMATS,
    VIDEO_FORMATS,
    VISUAL_FORMATS,
    Guarded,
    PackagePlan,
    ThreadPlan,
    check_thread,
    guard_plan,
    planner_request,
    thread_request,
)
from lgo.content.prompts import judge_request, niche_block, topic_request, writer_request
from lgo.content.schemas import (
    PROMPT_VERSION,
    CandidateScore,
    CandidateSet,
    JudgeScores,
    TopicPicks,
)
from lgo.core.time import IST, utcnow
from lgo.creative.production import produce
from lgo.creative.providers import Design
from lgo.db.models import (
    AuditLog,
    Claim,
    ClaimCheck,
    ClaimEvidence,
    ContentPackage,
    CreativeBrief,
    Draft,
    DraftVersion,
    EvidenceSnippet,
    Experiment,
    Idea,
    Niche,
    Review,
    Source,
    SourceItem,
    SourceItemMeta,
    Topic,
    TopicItem,
)
from lgo.experiments.niches import experiment_is_running, experiment_niche_ids
from lgo.orchestrator.jobs import ContentPipelinePayload
from lgo.providers.base import AllProvidersFailedError
from lgo.providers.router import ProviderRouter
from lgo.research.enrich import enrich, item_evidence, source_text_for
from lgo.research.fetch import SafeFetcher
from lgo.research.sources import AutomationFile, Ingestor, SourcesFile, ingest_all
from lgo.research.text import find_quote, first_person_phrases, unsupported_numbers
from lgo.strategy.engine import allocation_order, current_params
from lgo.strategy.feedback import hook_type
from lgo.strategy.policy import GUIDANCE_LIBRARY

WRITER = "content_pipeline"
SELECTED_STATES = ("in_review", "approved", "rejected", "ready_to_post", "published")
CANDIDATE_POOL = 20
ITEM_MAX_AGE = timedelta(days=7)


@dataclass
class RunSummary:
    fetched: dict[str, int] = field(default_factory=dict)
    fetch_errors: dict[str, str] = field(default_factory=dict)
    topics: int = 0
    candidates: int = 0
    selected: int = 0
    rejected: int = 0
    topic_errors: list[str] = field(default_factory=list)
    stopped_reason: str | None = None
    by_niche: dict[str, int] = field(default_factory=dict)
    research: dict[str, int] = field(default_factory=dict)


class ModelUnavailableError(RuntimeError):
    """The local model server or model is not available. Retried later; never faked."""

    retry_in = timedelta(minutes=30)


@dataclass(frozen=True)
class NicheProfile:
    """Detached, read-only copy of one niche. Each prompt is built from exactly one of these,
    so one niche's instructions cannot leak into another niche's drafts."""

    id: str
    name: str
    description: str
    audience: str
    core_topics: tuple[str, ...]
    keywords: tuple[str, ...]
    tone: str
    formats: tuple[str, ...]
    excluded_topics: tuple[str, ...]
    source_keys: tuple[str, ...]
    instructions: str

    @classmethod
    def of(cls, n: Niche) -> NicheProfile:
        return cls(
            id=n.id,
            name=n.name,
            description=n.description or "",
            audience=n.audience or "",
            core_topics=tuple(n.core_topics or ()),
            keywords=tuple(n.keywords or ()),
            tone=n.tone or "",
            formats=tuple(n.formats or ()),
            excluded_topics=tuple(n.excluded_topics or ()),
            source_keys=tuple(n.source_keys or ()),
            instructions=n.instructions or "",
        )


@dataclass(frozen=True)
class Lane:
    niche: NicheProfile | None
    experiment_id: str | None
    quota: int | None  # selected drafts wanted per niche in an experiment
    guidance: tuple[str, ...] = ()  # learned guidance texts for this lane (active strategy)
    style_order: tuple[str, ...] = ()  # writer formats, highest strategy priority first

    @property
    def label(self) -> str:
        return self.niche.name if self.niche else "General"


def _today_start_utc() -> datetime:
    start_ist = utcnow().astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    return start_ist.astimezone(UTC).replace(tzinfo=None)


def judge_by_number(scores: list[CandidateScore]) -> dict[int, CandidateScore]:
    """Map judge scores to candidates 1..5. Small models sometimes renumber (0-based or
    repeated numbers); when the numbers are not exactly 1..5, fall back to list order,
    which the schema guarantees has 5 entries."""
    numbers = [s.number for s in scores]
    if sorted(numbers) == [1, 2, 3, 4, 5]:
        return {s.number: s for s in scores}
    return {i: s for i, s in enumerate(scores, 1)}


def capacity(sf: sessionmaker[Session], auto: AutomationFile) -> tuple[int, int, int]:
    """(remaining today, selected today, waiting for review)."""
    with sf() as s:
        today = (
            s.scalar(
                select(func.count())
                .select_from(Draft)
                .where(
                    Draft.writer == WRITER,
                    Draft.status.in_(SELECTED_STATES),
                    Draft.created_at >= _today_start_utc(),
                )
            )
            or 0
        )
        backlog = (
            s.scalar(select(func.count()).select_from(Draft).where(Draft.status == "in_review"))
            or 0
        )
    remaining = min(auto.daily_draft_target - today, auto.review_backlog_limit - backlog)
    return max(0, remaining), today, backlog


class ContentPipeline:
    def __init__(
        self,
        sf: sessionmaker[Session],
        router: ProviderRouter,
        *,
        automation: AutomationFile,
        sources: SourcesFile,
        ingestor_factory,  # (job_id) -> Ingestor
        article_fetcher: SafeFetcher | None = None,
        model_check: Callable[[str], str | None] | None = None,
        plan_hint: Callable[[], str] | None = None,
        editor: bool = True,
        design: Design | None = None,
        running: Callable[[], bool] = lambda: True,
        operator_capacity: Callable[[], int] | None = None,
        assign_test: Callable[[str], tuple[str, ...]] | None = None,
    ) -> None:
        self._operator_capacity = operator_capacity
        self._assign_test = assign_test
        self._operator_run = False
        self._running = running
        self._sf = sf
        self._router = router
        self._auto = automation
        self._sources = sources
        self._ingestor_factory = ingestor_factory
        self._article_fetcher = article_fetcher
        self._model_check = model_check
        self._plan_hint = plan_hint
        self._editor = editor
        self._design = design or Design()

    def _remaining(self) -> int:
        if self._operator_run and self._operator_capacity is not None:
            return self._operator_capacity()
        return capacity(self._sf, self._auto)[0]

    # Worker handler signature: (run_id, payload) -> output ref
    def __call__(self, run_id: str, payload: BaseModel) -> str:
        assert isinstance(payload, ContentPipelinePayload)
        summary = self.run(run_id, payload)
        with self._sf() as s:
            row = AuditLog(
                actor="system", action="content.run", target=run_id, detail=summary.__dict__
            )
            s.add(row)
            s.commit()
            return row.id

    def run(self, run_id: str, payload: ContentPipelinePayload) -> RunSummary:
        summary = RunSummary()
        if not self._auto.automation_enabled or not self._running():
            raise RuntimeError("automation stop switch is on (config/automation.yaml)")

        self._strategy_id, params = current_params(self._sf)
        lanes = [self._steer(lane, params) for lane in self._lanes(payload)]
        self._packages = payload.packages
        self._operator_run = payload.operator
        if self._model_check is not None:
            problem = self._model_check(payload.route)
            if problem:
                raise ModelUnavailableError(problem)

        remaining = self._remaining()
        if remaining <= 0:
            summary.stopped_reason = "daily target reached or review backlog full"
            return summary

        if payload.fetch and self._auto.network_research_enabled:
            ingestor: Ingestor = self._ingestor_factory(None)
            for rep in ingest_all(ingestor, self._sources, force=payload.force_fetch):
                summary.fetched[rep.source] = rep.added
                if rep.error:
                    summary.fetch_errors[rep.source] = rep.error
        net_ok = payload.fetch and self._auto.network_research_enabled
        summary.research = enrich(
            self._sf, self._sources, self._article_fetcher if net_ok else None
        )

        per_topic = self._auto.selected_per_topic
        max_topics = min(
            payload.max_topics or self._auto.max_topics_per_run, math.ceil(remaining / per_topic)
        )
        done = 0
        if payload.auto and len(lanes) > 1:
            # Strategy-driven allocation: lanes ordered by the active strategy's niche weights.
            weights = params.get("niche_weights", {})
            by_id = {lane.niche.id: lane for lane in lanes if lane.niche}
            order = allocation_order(weights, list(by_id), max_topics)
            rounds = [[by_id[i] for i in order], lanes]  # then fill from any lane with topics
        else:
            rounds = None
        # Round-robin across lanes (niches) so an experiment gets comparable quantities.
        while done < max_topics and not summary.stopped_reason:
            progressed = False
            current = rounds.pop(0) if rounds else lanes
            for lane in current:
                if done >= max_topics:
                    break
                if not self._running():
                    summary.stopped_reason = "stopped: stop switch or job deadline"
                    break
                remaining = self._remaining()
                if remaining <= 0:
                    summary.stopped_reason = "daily target reached or review backlog full"
                    break
                lane_left = self._lane_remaining(lane)
                if lane_left is not None and lane_left <= 0:
                    continue
                topic_id = self._next_topic(run_id, payload.route, lane, max_topics - done)
                if topic_id is None:
                    continue
                k = min(per_topic, remaining, lane_left if lane_left is not None else per_topic)
                done += 1
                progressed = True
                summary.topics += 1
                try:
                    sel, rej = self._draft_topic(run_id, payload.route, topic_id, k, lane)
                except AllProvidersFailedError as exc:
                    summary.topic_errors.append(f"{topic_id}: {exc}")
                    continue
                summary.candidates += sel + rej
                summary.selected += sel
                summary.rejected += rej
                summary.by_niche[lane.label] = summary.by_niche.get(lane.label, 0) + sel
            if not progressed and not rounds:
                break

        if not summary.topics:
            summary.stopped_reason = (
                summary.stopped_reason or "no new source items to turn into topics"
            )
        if summary.topics and summary.candidates == 0 and summary.topic_errors:
            raise RuntimeError("every topic failed: " + " | ".join(summary.topic_errors)[:1500])
        return summary

    # --- lanes: which niche(s) this run works for ---------------------------------

    def _lanes(self, payload: ContentPipelinePayload) -> list[Lane]:
        with self._sf() as s:
            if payload.experiment_id:
                exp = s.get(Experiment, payload.experiment_id)
                if exp is None:
                    raise LookupError("experiment not found")
                if not experiment_is_running(exp):
                    raise RuntimeError(
                        f"experiment is {exp.status} or outside {exp.start_date}..{exp.end_date}"
                    )
                ids = experiment_niche_ids(self._sf, exp.id)
                niches = [s.get(Niche, i) for i in ids]
                active = [n for n in niches if n is not None and n.status == "active"]
                if not active:
                    raise RuntimeError("no active niches in this experiment")
                return [Lane(NicheProfile.of(n), exp.id, exp.drafts_per_niche) for n in active]
            if payload.niche_id:
                niche = s.get(Niche, payload.niche_id)
                if niche is None:
                    raise LookupError("niche not found")
                if niche.status != "active":
                    raise RuntimeError(f"niche is {niche.status}")
                return [Lane(NicheProfile.of(niche), None, None)]
            if payload.auto:
                active = list(
                    s.scalars(
                        select(Niche).where(Niche.status == "active").order_by(Niche.created_at)
                    )
                )
                if active:
                    return [Lane(NicheProfile.of(n), None, None) for n in active]
        return [Lane(None, None, None)]

    @staticmethod
    def _steer(lane: Lane, params: dict) -> Lane:
        """Attach the active strategy's learned guidance and format priorities to a lane."""
        g = params.get("guidance", {}) or {}
        keys = list(g.get("global", []))
        if lane.niche:
            keys += [k for k in g.get("niches", {}).get(lane.niche.id, []) if k not in keys]
        texts = tuple(GUIDANCE_LIBRARY[k] for k in keys if k in GUIDANCE_LIBRARY)
        fw = params.get("format_weights", {}) or {}
        order = tuple(sorted(fw, key=lambda f: -fw[f])) if fw else ()
        return Lane(lane.niche, lane.experiment_id, lane.quota, texts, order)

    def _lane_remaining(self, lane: Lane) -> int | None:
        if lane.experiment_id is None or lane.quota is None or lane.niche is None:
            return None
        with self._sf() as s:
            made = (
                s.scalar(
                    select(func.count())
                    .select_from(Draft)
                    .where(
                        Draft.experiment_id == lane.experiment_id,
                        Draft.niche_id == lane.niche.id,
                        Draft.status.in_(SELECTED_STATES),
                    )
                )
                or 0
            )
        return lane.quota - made

    def _source_ids(self, s: Session, niche: NicheProfile | None) -> list[str] | None:
        if niche is None or not niche.source_keys:
            return None
        urls = [str(sc.url) for sc in self._sources.sources if sc.key in niche.source_keys]
        return list(s.scalars(select(Source.id).where(Source.url.in_(urls))))

    # --- step 1: topics ---------------------------------------------------------

    def _next_topic(self, run_id: str, route: str, lane: Lane, k: int) -> str | None:
        niche_id = lane.niche.id if lane.niche else None
        cutoff = (utcnow() - ITEM_MAX_AGE).replace(tzinfo=None)
        with self._sf() as s:
            same_lane = Topic.niche_id.is_(None) if niche_id is None else Topic.niche_id == niche_id
            same_exp = (
                Topic.experiment_id.is_(None)
                if lane.experiment_id is None
                else Topic.experiment_id == lane.experiment_id
            )
            # leftover topics from an interrupted run are used first
            pending = s.scalar(
                select(Topic.id)
                .where(Topic.status == "new", same_lane, same_exp)
                .order_by(Topic.created_at, Topic.id)
                .limit(1)
            )
            if pending:
                return pending
            used_by_lane = (
                select(TopicItem.source_item_id)
                .join(Topic, Topic.id == TopicItem.topic_id)
                .where(same_lane)
            )
            q = select(SourceItem).where(
                SourceItem.origin == "fetched",
                SourceItem.fetched_at >= cutoff,
                SourceItem.id.not_in(used_by_lane),
            )
            source_ids = self._source_ids(s, lane.niche)
            if source_ids is not None:
                q = q.where(SourceItem.source_id.in_(source_ids))
            items = list(
                s.scalars(
                    # Best-ranked opportunities first; duplicate stories are skipped.
                    q.outerjoin(SourceItemMeta, SourceItemMeta.item_id == SourceItem.id)
                    .where(SourceItemMeta.duplicate_of.is_(None))
                    .order_by(
                        func.coalesce(SourceItemMeta.rank_score, 0).desc(),
                        SourceItem.fetched_at.desc(),
                        SourceItem.id,
                    )
                    .limit(CANDIDATE_POOL)
                )
            )
        if not items:
            return None

        want = max(1, min(k, 3))
        listing = [(n, it.text[:400].replace("\n", " — ")) for n, it in enumerate(items, 1)]
        result = self._router.generate(
            route,
            topic_request(listing, want, lane.niche, lane.guidance),
            TopicPicks,
            run_id=run_id,
            step="topic_pick",
            prompt_version=PROMPT_VERSION,
        )
        created: list[str] = []
        with self._sf() as s:
            for pick in result.parsed.picks[:want]:
                if not 1 <= pick.item <= len(items):
                    continue  # model referenced an item that does not exist
                item = items[pick.item - 1]
                topic = Topic(
                    title=item.text.split("\n", 1)[0][:200],
                    summary=f"{pick.angle}\nWhy: {pick.why}",
                    status="new",
                    slot_key=f"{niche_id or 'general'}:item:{item.id}",
                    niche_id=niche_id,
                    experiment_id=lane.experiment_id,
                )
                s.add(topic)
                try:
                    s.flush()
                except IntegrityError:
                    s.rollback()
                    continue
                s.add(TopicItem(topic_id=topic.id, source_item_id=item.id))
                created.append(topic.id)
            s.commit()
        return created[0] if created else None

    # --- step 2-4: candidates, evaluation, selection, persistence ----------------

    def _draft_topic(
        self, run_id: str, route: str, topic_id: str, k: int, lane: Lane
    ) -> tuple[int, int]:
        with self._sf() as s:
            topic = s.get(Topic, topic_id)
            assert topic is not None
            item = s.scalar(
                select(SourceItem)
                .join(TopicItem, TopicItem.source_item_id == SourceItem.id)
                .where(TopicItem.topic_id == topic_id)
            )
            assert item is not None
            source_text, item_id = source_text_for(s, item), item.id
            evidence = item_evidence(s, item)
            angle = (topic.summary or "").split("\n", 1)[0]
            topic_title = topic.title
            recent = list(
                s.scalars(
                    select(DraftVersion.text)
                    .join(Draft, Draft.id == DraftVersion.draft_id)
                    .where(Draft.status.in_(SELECTED_STATES))
                    .order_by(DraftVersion.created_at.desc())
                    .limit(200)
                )
            )

        if self._operator_run and self._assign_test is not None:
            lane = replace(lane, guidance=lane.guidance + self._assign_test(topic_id))

        guarded: Guarded | None = None
        if self._packages:
            planned = self._router.generate(
                route,
                planner_request(
                    source_text,
                    angle,
                    niche_block(lane.niche, lane.guidance),
                    self._plan_hint() if self._plan_hint else "",
                    evidence,
                ),
                PackagePlan,
                run_id=run_id,
                step="plan_package",
                prompt_version=PROMPT_VERSION,
            )
            guarded = guard_plan(planned.parsed, source_text, evidence=evidence)
            if guarded.plan.decision != "create":
                self._save_package(topic_id, lane, guarded, None, source_text, evidence=evidence)
                return 0, 0

        written = self._router.generate(
            route,
            writer_request(
                source_text, angle, lane.niche, lane.guidance, lane.style_order, evidence
            ),
            CandidateSet,
            run_id=run_id,
            step="draft_candidates",
            prompt_version=PROMPT_VERSION,
        )
        cands = written.parsed.candidates
        judged = self._router.generate(
            route,
            judge_request(source_text, cands, lane.niche, evidence),
            JudgeScores,
            run_id=run_id,
            step="judge_candidates",
            prompt_version=PROMPT_VERSION,
        )
        by_number = judge_by_number(judged.parsed.scores)

        evals: list[Evaluation] = []
        for i, cand in enumerate(cands, 1):
            others = recent + [c.text for j, c in enumerate(cands, 1) if j < i]
            ev = deterministic_checks(i, cand, source_text, others, evidence)
            if evidence == "headline" and cand.format == "explainer":
                ev.hard_fails.append("an explainer needs more than a headline")
            evals.append(apply_judge(ev, by_number.get(i)))
        chosen = {e.number for e in pick_best(evals, k=k, min_score=self._auto.min_score)}

        niche_id = lane.niche.id if lane.niche else None
        with self._sf() as s:
            idea = Idea(
                origin="agent",
                text=angle or "topic",
                topic_id=topic_id,
                slot_key=f"topic:{topic_id}",
                status="drafted",
                niche_id=niche_id,
                experiment_id=lane.experiment_id,
            )
            s.add(idea)
            try:
                s.flush()
            except IntegrityError:  # topic already drafted by an earlier (interrupted) run
                s.rollback()
                return 0, 0
            draft_ids: dict[int, str] = {}
            for ev, cand in zip(evals, cands, strict=True):
                status = (
                    "in_review"
                    if ev.number in chosen
                    else ("candidates" if ev.passed else "needs_changes")
                )
                draft = Draft(
                    idea_id=idea.id,
                    writer=WRITER,
                    status=status,
                    candidate_no=ev.number,
                    niche_id=niche_id,
                    experiment_id=lane.experiment_id,
                )
                s.add(draft)
                s.flush()
                draft_ids[ev.number] = draft.id
                version = DraftVersion(
                    draft_id=draft.id,
                    seq=1,
                    author=f"provider:{written.provider}",
                    text=cand.text,
                    char_count=len(cand.text),
                    llm_call_id=written.llm_call_id,
                    prompt_version=PROMPT_VERSION,
                    payload={
                        "format": cand.format,
                        "source_item_id": item_id,
                        "topic_id": topic_id,
                        "topic": topic_title,
                        "niche_id": niche_id,
                        "niche_name": lane.label,
                        "experiment_id": lane.experiment_id,
                        "model": written.model,
                        "judge_model": judged.model,
                    },
                )
                s.add(version)
                s.flush()
                for cr in ev.claims:
                    claim = Claim(version_id=version.id, text=cr.claim[:1000], kind="fact")
                    s.add(claim)
                    s.flush()
                    s.add(
                        ClaimCheck(
                            claim_id=claim.id,
                            verdict="supported" if cr.supported else "unsupported",
                            method="verbatim_quote",
                            checker_version=PROMPT_VERSION,
                            confidence="high" if cr.supported else "medium",
                        )
                    )
                    if cr.supported and cr.span:
                        snippet = s.scalar(
                            select(EvidenceSnippet).where(
                                EvidenceSnippet.source_item_id == item_id,
                                EvidenceSnippet.start == cr.span[0],
                                EvidenceSnippet.end == cr.span[1],
                            )
                        )
                        if snippet is None:
                            snippet = EvidenceSnippet(
                                source_item_id=item_id,
                                start=cr.span[0],
                                end=cr.span[1],
                                text=source_text[cr.span[0] : cr.span[1]],
                            )
                            s.add(snippet)
                            s.flush()
                        s.add(
                            ClaimEvidence(
                                claim_id=claim.id, snippet_id=snippet.id, quote=snippet.text
                            )
                        )
                s.add(
                    Review(
                        version_id=version.id,
                        reviewer="evaluator",
                        verdict=ev.verdict(),
                        scores={
                            **ev.scores,
                            "total": ev.total,
                            "selected": ev.number in chosen,
                            "judge_call_id": judged.llm_call_id,
                        },
                        reasons="\n".join(ev.hard_fails + ev.warnings) or None,
                    )
                )
            topic = s.get(Topic, topic_id)
            assert topic is not None
            topic.status = "used"
            s.commit()

        if self._editor:
            for ev in evals:
                if ev.number in chosen:
                    self._edit(
                        run_id,
                        route,
                        lane,
                        draft_ids[ev.number],
                        ev.text,
                        source_text,
                        recent,
                        evidence,
                    )
            if best_ev := max(
                (e for e in evals if e.number in chosen), key=lambda e: e.total, default=None
            ):
                with self._sf() as s:
                    latest = s.scalar(
                        select(DraftVersion.text)
                        .where(DraftVersion.draft_id == draft_ids[best_ev.number])
                        .order_by(DraftVersion.seq.desc())
                    )
                if latest:
                    best_ev.text = latest  # packages (threads/briefs) build on the edited post

        if guarded is not None:
            best = max(
                (e for e in evals if e.number in chosen), key=lambda e: e.total, default=None
            )
            primary = draft_ids[best.number] if best else None
            extra = (
                self._enrich_package(
                    run_id, route, lane, guarded, source_text, best.text if best else "", evidence
                )
                if best
                else {}
            )
            quality = {
                "selected_score": best.total if best else None,
                "scores": best.scores if best else {},
                "candidates_passed": sum(1 for e in evals if e.passed),
                "candidates": len(evals),
            }
            self._save_package(
                topic_id,
                lane,
                guarded,
                primary,
                source_text,
                extra,
                quality,
                idea_id=idea.id,
                evidence=evidence,
            )
        return len(chosen), len(evals) - len(chosen)

    # --- editing stage (Phase 2.4) -----------------------------------------------------

    def _edit(
        self,
        run_id: str,
        route: str,
        lane: Lane,
        draft_id: str,
        original: str,
        source: str,
        recent: list[str],
        evidence: str | None = None,
    ) -> bool:
        """Try one editorial revision. Keeps it only if every check passes again."""
        niche_text = niche_block(lane.niche, lane.guidance)
        outcome: EditOutcome | None = None
        call_ids: dict[str, str] = {}
        try:
            rev = self._router.generate(
                route,
                editor_request(source, original, niche_text),
                Revision,
                run_id=run_id,
                step="edit_post",
                prompt_version=EDITOR_VERSION,
            )
            call_ids["edit"] = rev.llm_call_id
            recheck = None
            if rev.parsed.text.strip() != original.strip():
                rc = self._router.generate(
                    route,
                    recheck_request(source, original, rev.parsed.text),
                    FactRecheck,
                    run_id=run_id,
                    step="recheck_revision",
                    prompt_version=EDITOR_VERSION,
                )
                recheck = rc.parsed
                call_ids["recheck"] = rc.llm_call_id
            outcome = assess(
                rev.parsed,
                original,
                source,
                [t for t in recent if t != original],
                recheck,
                evidence,
            )
        except Exception as exc:  # editing is optional: any failure keeps the original version
            reason = f"editor unavailable: {type(exc).__name__}"
            with self._sf() as s:
                v1 = s.scalar(
                    select(DraftVersion).where(
                        DraftVersion.draft_id == draft_id, DraftVersion.seq == 1
                    )
                )
                if v1 is not None:
                    s.add(
                        Review(
                            version_id=v1.id,
                            reviewer="editor",
                            verdict="warn",
                            scores={},
                            reasons=reason,
                        )
                    )
                    s.commit()
            return False

        with self._sf() as s:
            v1 = s.scalar(
                select(DraftVersion).where(DraftVersion.draft_id == draft_id, DraftVersion.seq == 1)
            )
            assert v1 is not None
            if outcome.accepted:
                v2 = DraftVersion(
                    draft_id=draft_id,
                    seq=2,
                    parent_id=v1.id,
                    author="agent:editor",
                    text=outcome.revised,
                    char_count=len(outcome.revised),
                    llm_call_id=call_ids.get("edit"),
                    prompt_version=EDITOR_VERSION,
                    payload={
                        **(v1.payload or {}),
                        "revision_of": v1.id,
                        "changes": outcome.changes,
                    },
                )
                s.add(v2)
                s.flush()
                for c in outcome.claims:
                    span = find_quote(c.quote, source)
                    claim = Claim(version_id=v2.id, text=c.claim[:1000], kind="fact")
                    s.add(claim)
                    s.flush()
                    s.add(
                        ClaimCheck(
                            claim_id=claim.id,
                            verdict="supported" if span else "unsupported",
                            method="verbatim_quote",
                            checker_version=EDITOR_VERSION,
                            confidence="high",
                        )
                    )
                s.add(
                    Review(
                        version_id=v2.id,
                        reviewer="editor",
                        verdict="pass",
                        scores={"recheck_call_id": call_ids.get("recheck")},
                        reasons=outcome.changes,
                    )
                )
            else:
                s.add(
                    Review(
                        version_id=v1.id,
                        reviewer="editor",
                        verdict="fail" if outcome.reasons != ["no change suggested"] else "pass",
                        scores={"rejected_revision": outcome.revised, "changes": outcome.changes},
                        reasons="\n".join(outcome.reasons),
                    )
                )
            s.commit()
        return outcome.accepted

    # --- packages (Phase 2.3) -------------------------------------------------------

    def _enrich_package(
        self,
        run_id: str,
        route: str,
        lane: Lane,
        guarded: Guarded,
        source_text: str,
        first: str,
        evidence: str | None = None,
    ) -> dict:
        """Thread posts and/or a creative brief, depending on the chosen format."""
        plan = guarded.plan
        niche_text = niche_block(lane.niche, lane.guidance)
        out: dict = {"thread": [], "brief": None, "notes": []}
        if plan.format in THREAD_FORMATS:
            res = self._router.generate(
                route,
                thread_request(source_text, first, plan.format, niche_text, evidence),
                ThreadPlan,
                run_id=run_id,
                step="write_thread",
                prompt_version=PROMPT_VERSION,
            )
            kept, dropped = check_thread(res.parsed.posts, source_text, first, evidence)
            out["notes"] += dropped
            if len(kept) >= 2:
                out["thread"] = [p.model_dump() for p in kept]
            else:
                out["notes"].append("too few thread posts passed the checks; kept as a single post")
                out["format"] = "single_post"
        if plan.needs_asset and plan.asset_kind:
            kind = plan.asset_kind
            visual = plan.format in VISUAL_FORMATS or plan.format in VIDEO_FORMATS
            try:
                spec, verified, notes = produce(
                    lambda req, model: (
                        self._router.generate(
                            route,
                            req,
                            model,
                            run_id=run_id,
                            step="creative_brief",
                            prompt_version=PROMPT_VERSION,
                        ).parsed
                    ),
                    kind,
                    source_text,
                    plan.why_it_matters,
                    niche_text,
                    self._design,
                    evidence,
                )
            except AllProvidersFailedError as exc:  # the post itself is still good
                spec, verified, notes = (
                    None,
                    False,
                    [f"no usable brief from the model: {exc}"[:300]],
                )
            out["notes"] += notes
            if spec is not None:
                out["brief"] = {"kind": kind, "spec": spec, "verified": verified}
            elif visual:
                out["notes"].append("kept as a single post without a visual")
                out["format"] = "single_post"
        return out

    def _save_package(
        self,
        topic_id: str,
        lane: Lane,
        guarded: Guarded,
        primary_draft_id: str | None,
        source_text: str,
        extra: dict | None = None,
        quality: dict | None = None,
        *,
        idea_id: str | None = None,
        evidence: str | None = None,
    ) -> str:
        plan = guarded.plan
        extra = extra or {}
        if plan.decision == "save_for_later":
            status = "saved_for_later"
        elif plan.decision == "reject" or primary_draft_id is None:
            status = "rejected_by_planner"
        else:
            status = "in_review"
        with self._sf() as s:
            topic = s.get(Topic, topic_id)
            item = s.scalar(
                select(SourceItem)
                .join(TopicItem, TopicItem.source_item_id == SourceItem.id)
                .where(TopicItem.topic_id == topic_id)
            )
            source = s.get(Source, item.source_id) if item else None
            first = (
                s.scalar(select(DraftVersion.text).where(DraftVersion.draft_id == primary_draft_id))
                if primary_draft_id
                else ""
            )
            pkg = ContentPackage(
                topic_id=topic_id,
                idea_id=idea_id,
                niche_id=lane.niche.id if lane.niche else None,
                experiment_id=lane.experiment_id,
                strategy_version_id=self._strategy_id,
                title=plan.title,
                evidence_level=evidence,
                pillar=plan.pillar,
                audience=lane.niche.audience if lane.niche else None,
                objective=plan.objective,
                format=extra.get("format", plan.format),
                format_reason=plan.format_reason,
                why_it_matters=plan.why_it_matters,
                status=status,
                hook_type=hook_type(first) if first else None,
                primary_draft_id=primary_draft_id,
                thread=extra.get("thread", []),
                body={
                    "planner_reason": plan.reason,
                    "notes": guarded.notes + extra.get("notes", []),
                    "source_url": item.url if item else None,
                    "headline_only": evidence == "headline",
                    "source_title": item.text.split("\n", 1)[0][:200] if item else None,
                    "source_name": source.name if source else None,
                },
                cta=plan.cta or None,
                needs_asset=bool(extra.get("brief")),
                asset_reason=plan.asset_reason or None,
                quality=quality or {},
                has_source_link=False,
            )
            s.add(pkg)
            try:
                s.flush()
            except IntegrityError:  # package already saved for this topic (interrupted run)
                s.rollback()
                existing = s.scalar(
                    select(ContentPackage.id).where(ContentPackage.topic_id == topic_id)
                )
                return existing or ""
            brief = extra.get("brief")
            if brief:
                s.add(
                    CreativeBrief(
                        package_id=pkg.id,
                        kind=brief["kind"],
                        spec=brief["spec"],
                        facts_verified=brief["verified"],
                        status="draft",
                        provider_hint="manual",
                    )
                )
            if topic is not None:
                topic.status = "used"
            s.add(
                AuditLog(
                    actor="system",
                    action=f"package.{status}",
                    target=pkg.id,
                    detail={"format": pkg.format, "notes": pkg.body.get("notes", [])},
                )
            )
            s.commit()
            return pkg.id


def decide(
    sf: sessionmaker[Session],
    draft_id: str,
    decision: str,
    reason: str | None,
    edited_text: str | None = None,
) -> None:
    """Human approve/reject from the dashboard. Approval does not publish anything.

    An optional edit is saved as a new human-authored version, after the same hard checks
    the generated text had to pass (no first person, no numbers missing from the source).
    """
    from lgo.db.models import Approval
    from lgo.studio.lifecycle import after_review

    if decision not in ("approve", "reject"):
        raise ValueError("decision must be approve or reject")
    with sf() as s:
        draft = s.get(Draft, draft_id)
        if draft is None or draft.status != "in_review":
            raise LookupError("draft is not waiting for review")
        if edited_text and decision == "approve":
            edited_text = edited_text.strip()
            latest = s.scalar(
                select(DraftVersion)
                .where(DraftVersion.draft_id == draft_id)
                .order_by(DraftVersion.seq.desc())
            )
            assert latest is not None
            if edited_text != latest.text:
                payload = latest.payload or {}
                item = (
                    s.get(SourceItem, payload.get("source_item_id"))
                    if payload.get("source_item_id")
                    else None
                )
                problems = []
                if len(edited_text) > 280:
                    problems.append("longer than 280 characters")
                if first_person_phrases(edited_text):
                    problems.append("first-person wording needs a verified profile fact")
                if item and unsupported_numbers(edited_text, item.text):
                    problems.append("contains a number that is not in the source")
                if problems:
                    raise ValueError("edit not saved: " + "; ".join(problems))
                s.add(
                    DraftVersion(
                        draft_id=draft_id,
                        seq=latest.seq + 1,
                        parent_id=latest.id,
                        author="human",
                        text=edited_text,
                        char_count=len(edited_text),
                        payload=payload,
                        prompt_version=latest.prompt_version,
                    )
                )
        draft.status = "approved" if decision == "approve" else "rejected"
        s.add(
            Approval(
                draft_id=draft_id, decision=decision, reason=(reason or None), decided_by="human"
            )
        )
        s.add(
            AuditLog(
                actor="human",
                action=f"draft.{decision}",
                target=draft_id,
                detail={"reason": reason or "", "edited": bool(edited_text)},
            )
        )
        s.commit()
    after_review(sf, draft_id, decision == "approve")
