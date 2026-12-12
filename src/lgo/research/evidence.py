"""What a source lets us say: headline, abstract/summary, or full article.

Stored as "headline", "summary" and "article". An abstract page (arXiv /abs/) is never a
full article, however long the page is.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from lgo.research.text import words

FULL_TEXT_MIN_CHARS = 400
SUMMARY_MIN_CHARS = 120
LABELS = {
    "headline": "headline only",
    "summary": "abstract or summary only",
    "article": "full article or document",
}
RANK = {"headline": 0, "summary": 1, "article": 2}

# Wording that claims the whole document was read.
_FULL_REVIEW = re.compile(
    r"\b(?:the (?:full|entire|whole|complete) (?:paper|study|report|article)"
    r"|(?:reading|read|reviewed|reviewing) the (?:full |entire |whole )?(?:paper|study|report)"
    r"|(?:paper|study)['’]s? (?:appendix|methods? section|discussion section|results section)"
    r"|(?:in|see) (?:section|appendix|table|figure) [\dA-Z]\b"
    r"|deep[- ]dive into the (?:paper|study)"
    r"|(?:full|complete) (?:breakdown|review|walkthrough) of the (?:paper|study))",
    re.I,
)


NOISE = re.compile(r"https?://\S+|\bthe post .{0,200}? appeared first on [^.\n]*\.?", re.I | re.S)


def is_abstract_page(url: str | None) -> bool:
    if not url:
        return False
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    return (host == "arxiv.org" or host.endswith(".arxiv.org")) and p.path.startswith("/abs/")


def evidence_level(item_text: str, article_text: str | None, article_url: str | None = None) -> str:
    if (
        article_text
        and len(article_text) >= FULL_TEXT_MIN_CHARS
        and not is_abstract_page(article_url)
    ):
        return "article"
    body = NOISE.sub(" ", item_text.split("\n", 1)[1] if "\n" in item_text else "")
    if len(" ".join(body.split())) >= SUMMARY_MIN_CHARS:
        return "summary"
    if article_text and len(article_text) >= FULL_TEXT_MIN_CHARS:  # abstract page for a headline
        return "summary"
    return "headline"


def overclaims(text: str, evidence: str | None) -> list[str]:
    """Phrases that present a headline or abstract as if the full document had been read."""
    if evidence not in ("headline", "summary"):
        return []
    return [m.group(0) for m in _FULL_REVIEW.finditer(text)]


def evidence_note(evidence: str | None) -> str:
    """Instruction line for prompts. Fixed text, never derived from the source."""
    if evidence == "headline":
        return (
            "\nEVIDENCE: only the headline is available. Do not explain details, causes, methods or results; "
            "say only what the headline says, or ask an open question."
        )
    if evidence == "summary":
        return (
            "\nEVIDENCE: only an abstract or short summary is available, not the full document. "
            "Never imply the full paper or article was read, and never describe sections, tables, appendices or methods that are not in the source text."
        )
    return ""


def niche_relevance(title: str, body: str, niches: list[tuple[list[str], list[str]]]) -> float:
    """How well a paper fits the best-matching active niche, 0-1.

    niches: (topics and keywords, excluded topics). A multi-word term counts in full when all
    its words appear and in part when some do; a match in the title counts double. Papers on
    an excluded topic score 0 for that niche."""
    in_title, in_body = set(words(title)), set(words(body))
    both = in_title | in_body
    best = 0.0
    for terms, excluded in niches:
        if any(set(words(x)) and set(words(x)) <= both for x in excluded):
            continue
        total = 0.0
        for term in terms:
            want = set(words(term))
            if not want:
                continue
            share = len(want & both) / len(want)
            if share < 0.5 or (len(want) > 1 and share <= 0.5):
                continue
            total += share * (2.0 if want <= in_title else 1.0)
        best = max(best, total / (total + 3.0))  # saturating: many weak hits never dominate
    return round(best, 4)
