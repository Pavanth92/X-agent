"""`lgo bench`: measure local Ollama models on the demo task.

Records, per model: cold first-call latency, warm median/p90 latency, output
tokens per second (from Ollama's own counts), VRAM vs system-RAM residency
(from Ollama /api/ps) and the JSON-schema pass rate. Every call goes through the
real router, so it is also written to llm_calls. Results are saved under
data/bench/ (gitignored). No quality score is computed: quality is judged by a
human on the Phase 2 eval set.
"""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

from lgo.core.config import ModelSpec, get_settings, load_providers
from lgo.core.time import utcnow
from lgo.orchestrator.pipelines import build_request
from lgo.providers.adapters.ollama import OllamaAdapter, loaded_models
from lgo.providers.base import AllProvidersFailedError
from lgo.providers.router import ProviderRouter
from lgo.runtime import build_runtime, think_settings
from lgo.schemas.idea import IdeaBrief

SAMPLE_IDEAS = (
    "Why I stopped using five different note apps and what I use now",
    "Small businesses in India adopting UPI QR codes changed how I think about payments",
    "Using an AI coding assistant for a weekend project: where it helped and where it did not",
    "The hardest part of building something alone is deciding what not to build",
    "What a beginner should learn first if they want to build simple AI tools",
)


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def bench_model(router: ProviderRouter, adapter: OllamaAdapter, tag: str, runs: int) -> dict:
    latencies: list[float] = []
    tps: list[float] = []
    ok = 0
    errors: list[str] = []
    residency: dict = {}
    cold: float | None = None
    for i in range(runs + 1):  # first call is the cold load, reported separately
        request = build_request(SAMPLE_IDEAS[i % len(SAMPLE_IDEAS)])
        started = time.perf_counter()
        try:
            result = router.generate("bench", request, IdeaBrief)
        except AllProvidersFailedError as exc:
            elapsed = time.perf_counter() - started
            errors.append("; ".join(exc.reasons))
            if i > 0:
                latencies.append(elapsed)
            continue
        elapsed = time.perf_counter() - started
        if i == 0:
            cold = elapsed
            for m in loaded_models(adapter):
                if m.get("name") == tag or m.get("model") == tag:
                    residency = {
                        "size_bytes": m.get("size"),
                        "size_vram_bytes": m.get("size_vram"),
                        "context_length": m.get("context_length"),
                    }
        else:
            latencies.append(elapsed)
        ok += 1
        if result.output_tokens and elapsed > 0 and i > 0:
            tps.append(result.output_tokens / elapsed)
    return {
        "model": tag,
        "runs": runs,
        "cold_first_call_s": round(cold, 2) if cold is not None else None,
        "warm_median_s": round(statistics.median(latencies), 2) if latencies else None,
        "warm_p90_s": round(_pct(latencies, 0.9), 2) if latencies else None,
        "output_tokens_per_s": round(statistics.median(tps), 1) if tps else None,
        "schema_pass": f"{ok}/{runs + 1}",
        "residency": residency,
        "errors": errors[:5],
    }


def run_bench(tags: list[str], runs: int = 10) -> int:
    settings = get_settings()
    providers = load_providers(settings.config_dir / "providers.yaml")
    ocfg = providers.providers["ollama"]
    adapter = OllamaAdapter(str(ocfg.base_url), think_by_model=think_settings(ocfg))
    status = adapter.status()
    if not status.reachable:
        print("Ollama is not reachable at", ocfg.base_url)
        return 1

    results = []
    for tag in tags:
        if tag not in status.models:
            print(f"skip {tag}: not pulled (run: ollama pull {tag})")
            continue
        ocfg.models["bench"] = ModelSpec(id=tag)
        providers.routes["bench"] = ["ollama:bench"]
        rt = build_runtime(settings, providers=providers, adapters={"ollama": adapter})
        print(f"benchmarking {tag} ({runs} warm runs)...")
        results.append(bench_model(rt.router, adapter, tag, runs))
        rt.engine.dispose()

    out_dir = settings.data_dir / "bench"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"bench-{utcnow():%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps({"ollama": status.version, "results": results}, indent=2), "utf-8")
    print(json.dumps(results, indent=2))
    print("saved", Path(out))
    return 0
