"""Live test against the local Ollama server. Skipped when Ollama or the model is unavailable."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from lgo.core.config import REPO_ROOT, load_providers
from lgo.providers.adapters.ollama import OllamaAdapter
from lgo.providers.ledger import Ledger
from lgo.providers.router import ProviderRouter
from lgo.runtime import think_settings
from lgo.schemas.llm import LLMRequest, Message

pytestmark = pytest.mark.ollama


class Answer(BaseModel):
    capital: str = Field(min_length=2, max_length=40)


def test_ollama_structured_output(session_factory) -> None:
    cfg = load_providers(REPO_ROOT / "config" / "providers.yaml")
    ocfg = cfg.providers["ollama"]
    adapter = OllamaAdapter(str(ocfg.base_url), think_by_model=think_settings(ocfg))
    status = adapter.status()
    if not status.reachable:
        pytest.skip("ollama not running")
    model_id = ocfg.models["small"].id
    if model_id not in status.models:
        pytest.skip(f"model {model_id} not pulled")

    router = ProviderRouter(cfg, {"ollama": adapter}, Ledger(session_factory))
    req = LLMRequest(
        task="live_check",
        system="Answer with JSON only.",
        messages=(Message(role="user", content="What is the capital of France?"),),
        max_output_tokens=200,
        temperature=0,
    )
    result = router.generate("demo", req, Answer)
    assert "paris" in result.parsed.capital.lower()
