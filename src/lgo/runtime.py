"""Wires settings, database, providers, pipelines and worker together."""

from __future__ import annotations

from dataclasses import dataclass

import yaml
from pydantic import BaseModel
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from lgo.content.pipeline import ContentPipeline
from lgo.core.config import (
    ProviderConfig,
    ProvidersFile,
    Settings,
    get_settings,
    load_providers,
)
from lgo.creative.providers import CreativeFile, load_creative
from lgo.db.migrate import upgrade_to_head
from lgo.db.session import make_engine, make_session_factory
from lgo.orchestrator.jobs import JobKind
from lgo.orchestrator.pipelines import DemoPipeline
from lgo.orchestrator.worker import Worker
from lgo.providers.adapters.fake import FakeAdapter
from lgo.providers.adapters.ollama import OllamaAdapter
from lgo.providers.base import ProviderAdapter
from lgo.providers.ledger import Ledger
from lgo.providers.router import ProviderRouter
from lgo.research.fetch import SafeFetcher
from lgo.research.sources import (
    AutomationFile,
    Ingestor,
    SourcesFile,
    automation_on,
    load_automation,
    load_sources,
)


def think_settings(provider: ProviderConfig) -> dict[str, bool]:
    return {m.id: m.think for m in provider.models.values() if m.think is not None}


@dataclass
class Runtime:
    settings: Settings
    providers: ProvidersFile
    engine: Engine
    sf: sessionmaker[Session]
    ledger: Ledger
    router: ProviderRouter
    ollama: OllamaAdapter | None
    worker: Worker
    automation: AutomationFile
    sources: SourcesFile
    creative: CreativeFile


def _operator_capacity(rt: Runtime) -> int:
    from lgo.operator.editorial import operator_capacity
    from lgo.operator.supervisor import config_of

    return operator_capacity(rt, config_of(rt)[0])


def build_runtime(
    settings: Settings | None = None,
    *,
    providers: ProvidersFile | None = None,
    adapters: dict[str, ProviderAdapter] | None = None,
    migrate: bool = True,
    fetcher: SafeFetcher | None = None,
    article_fetcher: SafeFetcher | None = None,
) -> Runtime:
    settings = settings or get_settings()
    providers = providers or load_providers(settings.config_dir / "providers.yaml")
    if migrate:
        upgrade_to_head(settings.db_path, settings.backup_dir)
    engine = make_engine(settings.db_path)
    sf = make_session_factory(engine)
    ledger = Ledger(sf)

    ollama: OllamaAdapter | None = None
    if adapters is None:
        adapters = {"fake": FakeAdapter()}
        ocfg = providers.providers.get("ollama")
        if ocfg is not None and ocfg.base_url is not None:
            ollama = OllamaAdapter(str(ocfg.base_url), think_by_model=think_settings(ocfg))
            adapters["ollama"] = ollama
        # No cloud adapters exist in Phase 1 (budget ₹0).
    elif isinstance(adapters.get("ollama"), OllamaAdapter):
        ollama = adapters["ollama"]  # type: ignore[assignment]  # injected (tests)

    router = ProviderRouter(providers, adapters, ledger)

    automation_path = settings.config_dir / "automation.yaml"
    automation = load_automation(automation_path)
    creative = load_creative(settings.config_dir / "creative.yaml")
    sources = load_sources(settings.config_dir / "sources.yaml")

    def stop_switch_off() -> bool:
        # Re-read on every request so flipping the file stops fetching immediately.
        try:
            current = load_automation(automation_path)
        except (OSError, ValueError, yaml.YAMLError):
            return False
        return current.automation_enabled and current.network_research_enabled

    safe_fetcher = fetcher or SafeFetcher(sources.allowed_hosts(), enabled=stop_switch_off)
    if article_fetcher is None and fetcher is None and sources.article_fetch.enabled:
        article_fetcher = SafeFetcher(
            frozenset(sources.article_fetch.allowed_hosts), enabled=stop_switch_off
        )

    def model_check(route: str) -> str | None:
        """None when the route's local model is ready; otherwise a message with the fix."""
        entries = providers.routes.get(route, [])
        for entry in entries:
            provider, key = entry.split(":", 1)
            if provider != "ollama" or ollama is None:
                return None
            model_id = providers.providers["ollama"].models[key].id
            st = ollama.status()
            if not st.reachable:
                return (
                    "Local model server (Ollama) is not running. Fix: start the Ollama app "
                    "(Start menu → Ollama) or run `ollama serve`, then retry."
                )
            if model_id not in st.models:
                return f"Model {model_id} is not installed. Fix: run `ollama pull {model_id}`."
            return None
        return None

    def todays_hint() -> str:
        from lgo.experiments.niches import today_ist
        from lgo.ops.planning import plan_hint

        return plan_hint(sf, today_ist())

    # Imported here: the operator modules import Runtime.
    from lgo.operator.learning import OPERATOR_RULES, writing_instructions
    from lgo.operator.supervisor import handlers as operator_handlers

    content = ContentPipeline(
        sf,
        router,
        automation=automation,
        sources=sources,
        ingestor_factory=lambda job_id: Ingestor(sf, safe_fetcher, job_id=job_id),
        article_fetcher=article_fetcher,
        model_check=model_check,
        plan_hint=todays_hint,
        design=creative.design,
        running=lambda: automation_on(automation_path) and not worker.overdue(),
        operator_capacity=lambda: _operator_capacity(holder[0]),
        assign_test=lambda topic_id: (*OPERATOR_RULES, *writing_instructions(sf, topic_id)),
    )

    holder: list[Runtime] = []  # filled below; the handlers need the finished runtime

    def optimise_job(run_id: str, payload: BaseModel) -> str:
        from lgo.strategy.engine import optimise

        result = optimise(sf)
        return f"v{result.version}{'+' if result.changed else '='}"

    worker = Worker(
        sf,
        {
            JobKind.DEMO_PIPELINE: DemoPipeline(sf, router),
            JobKind.CONTENT_PIPELINE: content,
            JobKind.OPTIMISE: optimise_job,
            **operator_handlers(lambda: holder[0]),
        },
    )
    rt = Runtime(
        settings,
        providers,
        engine,
        sf,
        ledger,
        router,
        ollama,
        worker,
        automation,
        sources,
        creative,
    )
    holder.append(rt)
    return rt
