"""Neutralise our own delimiter tags inside untrusted text, whatever their case or spacing."""

from __future__ import annotations

import re


def safe(text: str, tag: str) -> str:
    return re.sub(rf"<\s*(/?)\s*{re.escape(tag)}\b", r"< \1 " + tag, text, flags=re.I)
