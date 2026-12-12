"""Deterministic text utilities used by research and evaluation (no model calls)."""

from __future__ import annotations

import re
import unicodedata
from html import unescape
from html.parser import HTMLParser


class _TextExtractor(HTMLParser):
    _SKIP = frozenset({"script", "style", "noscript", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in {"p", "br", "li", "div", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return normalise_space("".join(parser.parts))


class _ArticleExtractor(HTMLParser):
    """Pull readable article text plus publisher/date metadata out of an HTML page."""

    _SKIP = frozenset(
        {
            "script",
            "style",
            "noscript",
            "template",
            "nav",
            "header",
            "footer",
            "aside",
            "form",
            "svg",
            "button",
        }
    )
    _BLOCK = frozenset({"p", "li", "h1", "h2", "h3", "h4", "blockquote", "pre"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.in_article = 0
        self.in_main = 0
        self.block: list[str] | None = None
        self.article: list[str] = []
        self.main: list[str] = []
        self.body: list[str] = []
        self.meta: dict[str, str] = {}
        self.time_attr: str | None = None
        self.title: list[str] = []
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key in {
                "article:published_time",
                "og:site_name",
                "og:title",
                "datepublished",
                "date",
                "citation_publication_date",
            }:
                self.meta.setdefault(key, a.get("content", ""))
            return
        if tag == "time" and a.get("datetime") and not self.time_attr:
            self.time_attr = a["datetime"]
        if tag == "title":
            self.in_title = True
        if tag in self._SKIP:
            self.skip += 1
        elif tag == "article":
            self.in_article += 1
        elif tag == "main":
            self.in_main += 1
        elif tag in self._BLOCK and not self.skip:
            self.block = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag == "article" and self.in_article:
            self.in_article -= 1
        elif tag == "main" and self.in_main:
            self.in_main -= 1
        elif tag in self._BLOCK and self.block is not None:
            text = " ".join("".join(self.block).split())
            if len(text) >= 25:
                self.body.append(text)
                if self.in_article:
                    self.article.append(text)
                if self.in_main:
                    self.main.append(text)
            self.block = None

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
        if self.block is not None and not self.skip:
            self.block.append(data)


def extract_article(html: str, max_chars: int = 8000) -> tuple[str, str | None, str | None]:
    """(text, published, site_name). Prefers <article>, then <main>, then all paragraphs."""
    p = _ArticleExtractor()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: S110 - malformed HTML: keep whatever was collected
        pass
    blocks = (
        p.article
        if sum(map(len, p.article)) >= 300
        else (p.main if sum(map(len, p.main)) >= 300 else p.body)
    )
    seen: set[str] = set()
    out: list[str] = []
    for b in blocks:
        if b not in seen:
            seen.add(b)
            out.append(b)
    text = normalise_space("\n".join(out))[:max_chars]
    published = (
        p.meta.get("article:published_time")
        or p.meta.get("datepublished")
        or p.meta.get("citation_publication_date")
        or p.time_attr
        or p.meta.get("date")
    )
    return text, (published or None), (p.meta.get("og:site_name") or None)


def title_tokens(title: str) -> set[str]:
    stop = {
        "the",
        "a",
        "an",
        "of",
        "to",
        "in",
        "for",
        "on",
        "and",
        "with",
        "is",
        "are",
        "now",
        "new",
        "how",
        "why",
        "what",
        "by",
        "at",
        "from",
        "your",
        "you",
    }
    return {w for w in words(title) if len(w) > 2 and w not in stop}


def title_similarity(a: str, b: str) -> float:
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def normalise_space(text: str) -> str:
    text = unicodedata.normalize("NFKC", unescape(text))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def for_matching(text: str) -> str:
    """Lower-case, unify quotes/dashes, collapse whitespace: used for verbatim-quote checks."""
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.translate(
        str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})
    )
    return re.sub(r"\s+", " ", text).strip()


def find_quote(quote: str, source: str) -> tuple[int, int] | None:
    """Locate `quote` in `source` ignoring case/whitespace/quote-style. Returns source offsets."""
    q = for_matching(quote)
    if len(q) < 8:
        return None
    # Build a normalised copy of source with an index map back to original offsets.
    norm_chars: list[str] = []
    index: list[int] = []
    prev_space = False
    for i, ch in enumerate(source):
        c = for_matching(ch) if not ch.isspace() else " "
        if c == " ":
            if prev_space or not norm_chars:
                continue
            prev_space = True
        else:
            prev_space = False
        for cc in c:
            norm_chars.append(cc)
            index.append(i)
    norm = "".join(norm_chars)
    pos = norm.find(q)
    if pos < 0:
        return None
    start = index[pos]
    end = index[pos + len(q) - 1] + 1
    return start, end


_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def words(text: str) -> list[str]:
    return _WORD.findall(for_matching(text))


def ngrams(text: str, n: int = 5) -> set[tuple[str, ...]]:
    w = words(text)
    return {tuple(w[i : i + n]) for i in range(len(w) - n + 1)}


def overlap(a: str, b: str, n: int = 5) -> float:
    """Share of `a`'s n-grams that also occur in `b` (0 = fully new wording, 1 = copied)."""
    ga = ngrams(a, n)
    if not ga:
        return 0.0
    return len(ga & ngrams(b, n)) / len(ga)


_NUMBER = re.compile(
    r"(?<![\w.])[$₹€£]?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|k|m|b|t|bn|gb|mb|tb|x)?(?![\w])", re.I
)


def numbers(text: str) -> list[str]:
    return [m.group(0).strip() for m in _NUMBER.finditer(text)]


def number_core(token: str) -> str:
    return re.sub(r"[^\d.]", "", token).rstrip(".")


def unsupported_numbers(text: str, source: str) -> list[str]:
    """Numbers in `text` whose digits do not appear anywhere in `source`."""
    source_cores = {number_core(t) for t in numbers(source)}
    out = []
    for token in numbers(text):
        core = number_core(token)
        if core and core not in source_cores:
            out.append(token)
    return out


# First-person statements. Strict mode: with no verified profile facts, any of these is
# treated as a claim about Lokesh and rejected.
_FIRST_PERSON = re.compile(
    r"\b(I|I'm|I've|I'd|I'll|Im|Ive|me|my|mine|myself|we|we're|we've|we'd|our|ours|us|ourselves)\b"
)
_FIRST_PERSON_CI = re.compile(
    r"\b(i'm|i've|i'd|i'll|me|my|mine|myself|we|we're|we've|we'd|our|ours|ourselves)\b", re.I
)


def first_person_phrases(text: str) -> list[str]:
    hits = {m.group(0) for m in _FIRST_PERSON.finditer(text)}
    hits |= {m.group(0) for m in _FIRST_PERSON_CI.finditer(text)}
    # "US" as a country abbreviation is not first person.
    hits.discard("US")
    return sorted(hits)


_BAIT = re.compile(
    r"\b(like|retweet|repost|rt|follow|bookmark|share|comment)\s+(and|if|for|me|us|this|below)\b"
    r"|\bturn on notifications\b|\bdrop a\b|\btag (a|someone|your)\b",
    re.I,
)


def engagement_bait(text: str) -> list[str]:
    return [m.group(0) for m in _BAIT.finditer(text)]


def hashtags(text: str) -> list[str]:
    return re.findall(r"(?<!\w)#\w+", text)


def readability_score(text: str) -> float:
    """1 to 5: short sentences and plain words score higher. Deterministic and rough."""
    sentences = [s for s in re.split(r"[.!?\n]+", text) if s.strip()]
    w = words(text)
    if not w or not sentences:
        return 1.0
    words_per_sentence = len(w) / len(sentences)
    long_share = sum(1 for x in w if len(x) >= 9) / len(w)
    score = 5.0
    score -= max(0.0, (words_per_sentence - 14) / 6)
    score -= max(0.0, (long_share - 0.15) * 10)
    return round(min(5.0, max(1.0, score)), 2)
