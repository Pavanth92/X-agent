# Ollama Benchmark (Phase 1)

Date: 2026-12-01. Machine: LAPTOP-CFCMSKJN, RTX 3050 6GB Laptop GPU (driver 610.91), 15.7 GB RAM, i7-13700HX. Ollama 0.40.19.
Conditions: Chrome left open (about 2.2 GB RAM free), on AC power. Numbers are from this one session, not averaged across days.

Task: the demo pipeline prompt (`DEMO_SYSTEM_PROMPT` + one idea) with the `IdeaBrief` JSON schema passed as Ollama's `format`. 5 sample ideas rotated. 1 cold call + 10 warm calls per model, all through the real router (each call is in `llm_calls`). Command: `uv run lgo bench <model> --runs 10`. Raw JSON in `data/bench/` (not committed).

## Results

| Model | Size on disk | Loaded size / in VRAM | Context | Cold first call | Warm median | Warm p90 | Output tokens/s | Valid JSON |
|---|---|---|---|---|---|---|---|---|
| `qwen3:4b` (think off) | 2.5 GB | 2.96 GB / 2.96 GB (100% GPU) | 4096 | 6.4 s | 5.9 s | 6.2 s | 27.6 | 11/11 |
| `qwen3:8b` (think off) | 5.2 GB | 5.58 GB / 3.92 GB (~70% GPU, rest in system RAM) | 4096 | 51.4 s | 17.2 s | 18.7 s | 7.6 | 11/11 |

GPU memory: 3,127 MiB with `qwen3:4b` loaded; 4,123 MiB with `qwen3:8b` (Ollama keeps headroom, so about 1.7 GB of the 8B model spilled to system RAM). Free system RAM fell from 2.3 GB to 1.3 GB while `qwen3:8b` was loaded.

## Findings

1. **Thinking mode must be off for structured output.** With qwen3's default "thinking" on, a 200-token output limit was used up by hidden reasoning, the JSON came back empty and the call took 229 s. With `think: false` the same request took under 13 s including model load. The setting is now per model in `config/providers.yaml`.
2. **Schema reliability is good.** Ollama's schema-constrained decoding plus Pydantic validation gave 11/11 valid briefs for `qwen3:4b`.
3. **`qwen3:4b` fits entirely in VRAM** with about 3 GB to spare, so it does not compete for the laptop's scarce system RAM.
4. **`qwen3:8b` does not fit in 6 GB VRAM.** About 30% of it runs from system RAM, which makes it about 3× slower (17 s vs 6 s per brief, 7.6 vs 27.6 tokens/s) and takes 51 s to load cold.

## Quality limitations observed (qwen3:4b, 3 sample briefs read by hand)

These are observations, not scores. Quality will be measured against vi's labelled examples in Phase 2.

- The `angle` field often came back as a category label ("Business", "AI tools in everyday tech use") instead of a one-sentence angle. The field description needs tightening.
- Hooks are generic ("Ever feel like…", "Ever tried…").
- One hook implied a personal experience ("I did, and here's what happened"), even though the prompt says not to invent experiences. It did also ask Lokesh which project it was. A deterministic check for first-person claims is needed in Phase 2 (Brand Guardian).
- It sometimes suggests illustrative examples ("a startup founder who…") that would need a real source. It did list these under `evidence_needed`, which is the intended behaviour.
- It correctly routed statistics (UPI adoption share, cost per transaction) to `evidence_needed` instead of inventing numbers.

## Quality comparison (qwen3:8b, same 2 ideas)

- Better `angle` sentences ("How UPI QR codes are transforming small businesses in India") and smoother hooks.
- **But it followed the safety rules worse:** for both ideas it returned *empty* `evidence_needed` and `needs_lokesh_input`, and it wrote "Started a weekend project with an AI coding assistant" as if it were Lokesh's own experience. It also stated "faster and more secure" without flagging it for a source.

## Recommendation (for vi to confirm)

Keep **`qwen3:4b` as the default** (`config/providers.yaml` route `demo`): it is 3× faster, fits fully in VRAM, and in this small sample it was the one that flagged facts and asked for Lokesh's real details instead of inventing them. Keep `qwen3:8b` installed for a side-by-side test on the Phase 2 eval set, where vi's own ratings decide. If disk space matters more, `qwen3:8b` can be removed with `ollama rm qwen3:8b` (frees 5.2 GB).

Both observations come from 2–3 samples per model and must not be read as a quality ranking.
