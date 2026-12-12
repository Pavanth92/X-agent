"""Asset checks. Automatic ones cover what a program can verify; the rest is a human checklist.

No model looks at the image and no text is read from it automatically: the reviewer types the
words they see, and those words are checked against the source.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

from lgo.creative.production import VIDEO_KINDS, shown_text, size_for
from lgo.research.text import for_matching, number_core, numbers, unsupported_numbers

MAX_PIXELS = 50_000_000
MIN_WIDTH, MIN_HEIGHT = 600, 335
GOOD_WIDTH = 1080
RATIO_TOLERANCE = 0.05
MAX_WORDS = 60  # more text than this is unreadable in a phone timeline

CHECKLIST: tuple[tuple[str, str, bool], ...] = (
    # key, question, "not applicable" allowed
    ("message", "It communicates the intended message", False),
    ("numbers", "Every number shown is supported by the source", True),
    ("quotations", "Every quotation is accurate and attributed", True),
    ("labels", "Labels and diagrams are correct", True),
    ("no_fabrication", "There are no invented statistics or findings", False),
    ("logos", "Logos and brand marks are used appropriately", True),
    ("readable", "It is readable at the size X shows on a phone", False),
    ("design", "It matches the account's visual direction", False),
)


@dataclass
class ImageInfo:
    width: int | None
    height: int | None
    animated: bool = False


def image_info(data: bytes, mime: str) -> ImageInfo:
    """Width and height from the file header (no decoding)."""
    try:
        if mime == "image/png" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return ImageInfo(w, h, b"acTL" in data[:4096])
        if mime == "image/gif":
            w, h = struct.unpack("<HH", data[6:10])
            return ImageInfo(w, h, data.count(b"\x21\xf9\x04") > 1)
        if mime == "image/jpeg":
            return _jpeg(data)
        if mime == "image/webp":
            return _webp(data)
    except (struct.error, IndexError):
        pass
    return ImageInfo(None, None)


def _jpeg(data: bytes) -> ImageInfo:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF or data[i + 1] == 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            i += 2
            continue
        size = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return ImageInfo(w, h)
        if marker == 0xDA or size < 2:
            break
        i += 2 + size
    return ImageInfo(None, None)


def _webp(data: bytes) -> ImageInfo:
    chunk = data[12:16]
    if chunk == b"VP8X":
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return ImageInfo(w, h, bool(data[20] & 0x02))
    if chunk == b"VP8 ":
        w, h = struct.unpack("<HH", data[26:30])
        return ImageInfo(w & 0x3FFF, h & 0x3FFF)
    if chunk == b"VP8L":
        bits = struct.unpack("<I", data[21:25])[0]
        return ImageInfo((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    return ImageInfo(None, None)


def has_location_data(data: bytes) -> bool:
    """EXIF or XMP block present (may hold GPS position or camera details)."""
    head = data[:262_144]
    return b"Exif\x00\x00" in head or b"eXIf" in head or b"EXIF" in head or b"exif:GPS" in head


def automatic_checks(
    info: ImageInfo, asset_type: str, kind: str | None, slot: int, alt_text: str | None
) -> dict[str, list[str]]:
    """{"fails": [...], "warnings": [...], "not_checked": [...]}"""
    fails: list[str] = []
    warn: list[str] = []
    todo = ["Words, numbers, labels, logos and design are not machine-read: a person checks them."]
    video_slot = kind in VIDEO_KINDS and slot == 0
    if asset_type == "video":
        todo.append("Video length, size and sound are not checked automatically.")
    elif not info.width or not info.height:
        fails.append("the image size could not be read; the file may be damaged")
    else:
        w, h = info.width, info.height
        if w < MIN_WIDTH or h < MIN_HEIGHT:
            fails.append(f"too small for X ({w}x{h}; needs at least {MIN_WIDTH}x{MIN_HEIGHT})")
        elif w < GOOD_WIDTH:
            warn.append(f"only {w} px wide; {GOOD_WIDTH} or more stays sharp on phones")
        if w * h > MAX_PIXELS:
            fails.append(f"too many pixels ({w}x{h})")
        if kind:
            ew, eh = (1600, 900) if kind in VIDEO_KINDS else size_for(kind)
            if abs(w / h - ew / eh) / (ew / eh) > RATIO_TOLERANCE:
                warn.append(f"shape {w}x{h} differs from the brief ({ew}x{eh}); X may crop it")
    if video_slot and asset_type != "video":
        fails.append("this slot needs a video file (MP4)")
    if kind is not None and not video_slot and asset_type == "video":
        fails.append("this slot needs an image, not a video")
    if not (alt_text or "").strip():
        warn.append("no alt text")
    return {"fails": fails, "warnings": warn, "not_checked": todo}


@dataclass
class ReviewInput:
    answers: dict[str, str]  # key -> yes | no | na
    visible_text: str = ""
    no_text: bool = False
    notes: str = ""


@dataclass
class ReviewOutcome:
    approved: bool
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def assess_review(
    rv: ReviewInput,
    checks: dict[str, Any],
    kind: str | None,
    spec: dict[str, Any],
    source: str,
    slot: int = 0,
) -> ReviewOutcome:
    """Approval needs every checklist answer and typed words that the source supports."""
    problems = list(checks.get("fails", []))
    warnings: list[str] = []
    for key, question, na_ok in CHECKLIST:
        a = rv.answers.get(key, "")
        if not (a == "yes" or (a == "na" and na_ok)):
            problems.append(f"not confirmed: {question}")
    text = rv.visible_text.strip()
    if not text and not rv.no_text:
        problems.append("type the words visible on the asset, or tick that it has no text")
    if text and rv.no_text:
        problems.append("'no text' is ticked but words were typed")
    if text:
        if bad := unsupported_numbers(text, source):
            problems.append("number on the asset is not in the source: " + ", ".join(bad))
        seen = numbers(text)
        if seen and rv.answers.get("numbers") == "na":
            problems.append("the asset shows numbers, so the numbers check cannot be 'n/a'")
        if any(q in text for q in '“”"') and rv.answers.get("quotations") == "na":
            problems.append("the asset shows a quotation, so that check cannot be 'n/a'")
        if len(text.split()) > MAX_WORDS:
            warnings.append(f"more than {MAX_WORDS} words on one image is hard to read")
        allowed = shown_text(kind, spec, slot) if kind else []
        if allowed:
            have = for_matching(text)
            missing = [a for a in allowed if for_matching(a) not in have]
            if missing:
                warnings.append("in the brief but not seen: " + "; ".join(missing)[:300])
            known = {number_core(n) for a in allowed for n in numbers(a)}
            extra = [n for n in seen if number_core(n) not in known]
            if extra:
                warnings.append("numbers that are not in the brief: " + ", ".join(extra))
    return ReviewOutcome(not problems, problems, warnings)
