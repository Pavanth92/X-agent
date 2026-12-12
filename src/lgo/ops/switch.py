"""The global stop switch lives in config/automation.yaml (a file, so model output can never
flip it). The dashboard changes only the `automation_enabled` line and keeps comments."""

from __future__ import annotations

import os
import re
from pathlib import Path

_LINE = re.compile(r"^automation_enabled:\s*(true|false)\b.*$", re.M)


def set_automation(path: Path, enabled: bool) -> None:
    text = path.read_text(encoding="utf-8")
    value = "true" if enabled else "false"
    if _LINE.search(text):
        text = _LINE.sub(f"automation_enabled: {value}", text, count=1)
    else:
        text = f"automation_enabled: {value}\n" + text
    tmp = path.with_name(path.name + ".tmp")  # replace in one step: never a half-written switch
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


RECOVERY = (
    (
        "Ollama) is not running",
        "Start the Ollama app (Start menu → Ollama) or run `ollama serve`, then press Retry.",
    ),
    ("is not installed", "Install the model: `ollama pull qwen3:4b`, then press Retry."),
    (
        "stop switch",
        "The automation stop switch is on. Turn automation back on below if you want runs to continue.",
    ),
    (
        "timeout",
        "The local model or a source was too slow. Close heavy apps (e.g. Chrome) and press Retry.",
    ),
    (
        "network error",
        "Check the internet connection; research sources could not be reached. Press Retry later.",
    ),
    (
        "experiment is",
        "The experiment is paused, finished or outside its dates. Resume it or use a normal run.",
    ),
    (
        "every topic failed",
        "The model could not produce valid drafts. Check Settings → model usage for errors, then Retry.",
    ),
)


def advice(error: str | None) -> str:
    if not error:
        return ""
    low = error.lower()
    for needle, tip in RECOVERY:
        if needle.lower() in low:
            return tip
    return "Open Recent runs on the Overview for details, then press Retry. If it keeps failing, restore the latest backup (docs/DAILY_OPERATIONS.md)."
