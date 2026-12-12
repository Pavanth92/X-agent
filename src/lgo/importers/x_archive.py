"""Importer for the official X data archive (the zip from Settings → Your account →
Download an archive of your data).

Safety rules (milestone 1):
- The zip is read in place with `zipfile`; nothing is extracted to disk and nothing
  in it is executed. The `.js` files are JSON behind a `window.YTD.<name>.partN = `
  prefix; only that prefix is stripped and the rest goes to `json.loads`.
- Only an allow-list of members is ever opened: posts (`tweets*.js`), `account.js`
  and `profile.js`. Direct messages, contacts, IP logs, likes, followers, media and
  everything else are never read.
- From `account.js` only username, account id, display name and creation date are
  kept (it also holds email/phone, which are dropped).
- Member sizes and compression ratios are capped (zip-bomb protection).
- The archive's SHA-256 is recorded; importing the same archive twice is a no-op.
- Every post is validated with Pydantic before use; invalid records are counted and
  reported, never silently fixed.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.redact import fingerprint
from lgo.db.models import Account, AuditLog, Import, Source, SourceItem

MAX_MEMBER_BYTES = 300 * 1024 * 1024  # uncompressed size of any file we read
MAX_COMPRESSION_RATIO = 200
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024 * 1024  # media can make archives large; we never read media

_POSTS_RE = re.compile(r"^(?:.*/)?data/(tweets|tweet)(-part\d+)?\.js$")
_ACCOUNT_RE = re.compile(r"^(?:.*/)?data/account\.js$")
_PROFILE_RE = re.compile(r"^(?:.*/)?data/profile\.js$")
_YTD_PREFIX = re.compile(r"^\s*window\.YTD\.[A-Za-z0-9_]+\.part\d+\s*=\s*", re.ASCII)
_STATUS_URL = re.compile(r"^https?://(?:www\.|mobile\.)?(?:twitter|x)\.com/[^/]+/status/\d+", re.I)
_X_DATE = "%a %b %d %H:%M:%S %z %Y"


class ArchiveError(ValueError):
    """The file is not a usable official X archive. The message says why."""


class PostType(StrEnum):
    ORIGINAL = "original"
    THREAD_PART = "thread_part"  # reply to the account's own post (thread continuation)
    QUOTE = "quote"
    REPLY = "reply"  # reply to someone else
    REPOST = "repost"  # "RT @…": not the account's own words


OWN_WORDS = (PostType.ORIGINAL, PostType.THREAD_PART, PostType.QUOTE)


class ArchiveAccount(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    username: str = Field(min_length=1, max_length=50)
    account_id: str = Field(pattern=r"^\d{1,25}$")
    display_name: str | None = Field(default=None, max_length=100)
    created_at: str | None = None


class ArchiveProfile(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    bio: str | None = Field(default=None, max_length=1000)
    website: str | None = Field(default=None, max_length=500)
    location: str | None = Field(default=None, max_length=200)


class ArchivePost(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(pattern=r"^\d{1,25}$")
    created_at: datetime
    text: str = Field(min_length=1, max_length=30_000)
    lang: str | None = Field(default=None, max_length=10)
    type: PostType
    reply_to_status_id: str | None = None
    reply_to_screen_name: str | None = None
    urls: tuple[str, ...] = ()
    hashtags: tuple[str, ...] = ()
    mentions: tuple[str, ...] = ()
    has_media: bool = False
    # Counts as recorded in the archive at export time. Not a performance measurement.
    likes_at_export: int | None = None
    reposts_at_export: int | None = None

    @field_validator("created_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("timestamp without timezone")
        return value.astimezone(UTC)


@dataclass
class ParsedArchive:
    sha256: str
    account: ArchiveAccount
    profile: ArchiveProfile | None
    posts: list[ArchivePost]
    invalid_records: int = 0
    duplicate_records: int = 0
    members_read: list[str] = field(default_factory=list)
    members_ignored: int = 0

    def counts_by_type(self) -> dict[str, int]:
        return dict(Counter(p.type.value for p in self.posts))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_ytd(raw: bytes, member: str) -> list[Any]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ArchiveError(f"{member} is not UTF-8") from exc
    match = _YTD_PREFIX.match(text)
    if not match:
        raise ArchiveError(f"{member} does not have the expected window.YTD prefix")
    try:
        data = json.loads(text[match.end() :].rstrip().rstrip(";"))
    except json.JSONDecodeError as exc:
        raise ArchiveError(f"{member} is not valid JSON after the prefix") from exc
    if not isinstance(data, list):
        raise ArchiveError(f"{member} does not contain a list")
    return data


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if info.file_size > MAX_MEMBER_BYTES:
        raise ArchiveError(f"{info.filename} is larger than the {MAX_MEMBER_BYTES} byte limit")
    if info.compress_size and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
        raise ArchiveError(f"{info.filename} has a suspicious compression ratio")
    with zf.open(info) as fh:
        data = fh.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise ArchiveError(f"{info.filename} exceeded the size limit while reading")
    return data


def _classify(tweet: dict[str, Any], own_id: str) -> PostType:
    text = str(tweet.get("full_text") or tweet.get("text") or "")
    if text.startswith("RT @"):
        return PostType.REPOST
    if tweet.get("in_reply_to_status_id_str") or tweet.get("in_reply_to_status_id"):
        reply_user = str(
            tweet.get("in_reply_to_user_id_str") or tweet.get("in_reply_to_user_id") or ""
        )
        return PostType.THREAD_PART if reply_user == own_id else PostType.REPLY
    urls = [u.get("expanded_url", "") for u in (tweet.get("entities") or {}).get("urls", []) or []]
    if any(_STATUS_URL.match(u or "") for u in urls):
        return PostType.QUOTE
    return PostType.ORIGINAL


def _to_post(obj: Any, own_id: str) -> ArchivePost:
    tweet = obj.get("tweet", obj) if isinstance(obj, dict) else None
    if not isinstance(tweet, dict):
        raise ValueError("record is not an object")
    entities = tweet.get("entities") or {}
    ext = tweet.get("extended_entities") or {}

    def _int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return ArchivePost(
        id=str(tweet.get("id_str") or tweet.get("id") or ""),
        created_at=datetime.strptime(str(tweet.get("created_at")), _X_DATE),
        text=html.unescape(str(tweet.get("full_text") or tweet.get("text") or "")),
        lang=tweet.get("lang"),
        type=_classify(tweet, own_id),
        reply_to_status_id=tweet.get("in_reply_to_status_id_str"),
        reply_to_screen_name=tweet.get("in_reply_to_screen_name"),
        urls=tuple(
            str(u.get("expanded_url"))
            for u in entities.get("urls", []) or []
            if u.get("expanded_url")
        ),
        hashtags=tuple(
            str(h.get("text")) for h in entities.get("hashtags", []) or [] if h.get("text")
        ),
        mentions=tuple(
            str(m.get("screen_name"))
            for m in entities.get("user_mentions", []) or []
            if m.get("screen_name")
        ),
        has_media=bool(entities.get("media") or ext.get("media")),
        likes_at_export=_int(tweet.get("favorite_count")),
        reposts_at_export=_int(tweet.get("retweet_count")),
    )


def read_archive(path: Path) -> ParsedArchive:
    path = Path(path)
    if not path.is_file():
        raise ArchiveError(f"{path} does not exist")
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ArchiveError("archive is larger than the 20 GB limit")
    if not zipfile.is_zipfile(path):
        raise ArchiveError("not a zip file")
    digest = sha256_file(path)

    with zipfile.ZipFile(path) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        names = [PurePosixPath(i.filename).as_posix() for i in infos]
        account_infos = [i for i, n in zip(infos, names, strict=True) if _ACCOUNT_RE.match(n)]
        profile_infos = [i for i, n in zip(infos, names, strict=True) if _PROFILE_RE.match(n)]
        post_infos = [i for i, n in zip(infos, names, strict=True) if _POSTS_RE.match(n)]
        if not account_infos:
            raise ArchiveError(
                "data/account.js not found: this does not look like an official X archive"
            )
        if not post_infos:
            raise ArchiveError("no data/tweets*.js file found in the archive")
        read = [account_infos[0], *profile_infos[:1], *sorted(post_infos, key=lambda i: i.filename)]

        acc_records = _load_ytd(_read_member(zf, account_infos[0]), account_infos[0].filename)
        try:
            acc = acc_records[0]["account"]
            account = ArchiveAccount(
                username=acc["username"],
                account_id=str(acc["accountId"]),
                display_name=acc.get("accountDisplayName"),
                created_at=acc.get("createdAt"),
            )
        except (IndexError, KeyError, TypeError, ValidationError) as exc:
            raise ArchiveError("data/account.js has an unexpected structure") from exc

        profile: ArchiveProfile | None = None
        if profile_infos:
            prof_records = _load_ytd(_read_member(zf, profile_infos[0]), profile_infos[0].filename)
            try:
                desc = (prof_records[0]["profile"] or {}).get("description") or {}
                profile = ArchiveProfile(
                    bio=desc.get("bio") or None,
                    website=desc.get("website") or None,
                    location=desc.get("location") or None,
                )
            except (IndexError, KeyError, TypeError, ValidationError):
                profile = None

        posts: dict[str, ArchivePost] = {}
        invalid = duplicates = 0
        for info in sorted(post_infos, key=lambda i: i.filename):
            for record in _load_ytd(_read_member(zf, info), info.filename):
                try:
                    post = _to_post(record, account.account_id)
                except (ValidationError, ValueError, TypeError, AttributeError):
                    invalid += 1
                    continue
                if post.id in posts:
                    duplicates += 1
                    continue
                posts[post.id] = post

    ordered = sorted(posts.values(), key=lambda p: (p.created_at, int(p.id)))
    return ParsedArchive(
        sha256=digest,
        account=account,
        profile=profile,
        posts=ordered,
        invalid_records=invalid,
        duplicate_records=duplicates,
        members_read=[i.filename for i in read],
        members_ignored=len(infos) - len(read),
    )


# --- selection for review files ----------------------------------------------


def recent_originals(parsed: ParsedArchive, limit: int = 300) -> list[ArchivePost]:
    own = [p for p in parsed.posts if p.type in (PostType.ORIGINAL, PostType.THREAD_PART)]
    return own[-limit:]


def representative_sample(parsed: ParsedArchive, size: int = 100) -> list[ArchivePost]:
    """Evenly spaced across the account's whole history (deterministic, no randomness)."""
    own = [p for p in parsed.posts if p.type in (PostType.ORIGINAL, PostType.THREAD_PART)]
    if len(own) <= size:
        return own
    step = (len(own) - 1) / (size - 1)
    return [own[round(i * step)] for i in range(size)]


def post_record(post: ArchivePost, *, in_sample: bool = False) -> dict[str, Any]:
    data = post.model_dump(mode="json")
    data["in_representative_sample"] = in_sample
    return data


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def export_review_files(parsed: ParsedArchive, out_dir: Path) -> dict[str, Path]:
    recent = recent_originals(parsed)
    sample = representative_sample(parsed)
    sample_ids = {p.id for p in sample}
    files = {
        "recent": out_dir / "lokesh_posts.jsonl",
        "sample": out_dir / "lokesh_posts_sample.jsonl",
    }
    write_jsonl(files["recent"], [post_record(p, in_sample=p.id in sample_ids) for p in recent])
    write_jsonl(files["sample"], [post_record(p, in_sample=True) for p in sample])
    return files


# --- database import ---------------------------------------------------------


@dataclass
class ImportResult:
    status: str  # "imported" | "already_imported"
    import_id: str
    archive_sha256: str
    posts_seen: int
    posts_added: int
    posts_already_present: int
    by_type: dict[str, int]
    invalid_records: int
    duplicate_records: int


def import_archive(
    sf: sessionmaker[Session], path: Path, *, expected_handle: str, actor: str = "human"
) -> tuple[ImportResult, ParsedArchive]:
    """Validate the archive belongs to `expected_handle`, then store the account's own posts.

    Reposts and replies to other people are counted but not stored as voice material.
    """
    parsed = read_archive(path)
    if parsed.account.username.lower() != expected_handle.lower().lstrip("@"):
        raise ArchiveError(
            f"archive belongs to @{parsed.account.username}, not @{expected_handle.lstrip('@')}"
        )

    with sf() as s:
        existing = s.scalar(
            select(Import).where(Import.kind == "x_archive", Import.content_hash == parsed.sha256)
        )
        if existing is not None:
            return (
                ImportResult(
                    "already_imported",
                    existing.id,
                    parsed.sha256,
                    len(parsed.posts),
                    0,
                    len(parsed.posts),
                    parsed.counts_by_type(),
                    parsed.invalid_records,
                    parsed.duplicate_records,
                ),
                parsed,
            )

        account = s.scalar(select(Account).where(Account.handle == parsed.account.username))
        if account is None:
            account = Account(handle=parsed.account.username, role="own")
            s.add(account)
        source = s.scalar(
            select(Source).where(Source.kind == "x_archive", Source.name == "X archive")
        )
        if source is None:
            source = Source(
                kind="x_archive", name="X archive", enabled=False, trust="untrusted", tier=1
            )
            s.add(source)
        s.flush()

        known = set(
            s.scalars(select(SourceItem.external_id).where(SourceItem.source_id == source.id))
        )
        imp = Import(
            kind="x_archive", file_name=Path(path).name, content_hash=parsed.sha256, actor=actor
        )
        s.add(imp)
        s.flush()

        added = present = 0
        for post in parsed.posts:
            if post.type not in OWN_WORDS:
                continue
            if post.id in known:
                present += 1
                continue
            s.add(
                SourceItem(
                    source_id=source.id,
                    account_id=account.id,
                    external_id=post.id,
                    url=f"https://x.com/{parsed.account.username}/status/{post.id}",
                    text=post.text,
                    lang=post.lang,
                    published_at=post.created_at.replace(tzinfo=None),
                    untrusted=True,
                    content_hash=hashlib.sha256(post.text.encode("utf-8")).hexdigest(),
                    origin="imported",
                    import_id=imp.id,
                )
            )
            added += 1
        imp.row_count = added
        s.add(
            AuditLog(
                actor=actor,
                action="import.x_archive",
                target=imp.id,
                detail={
                    "archive_sha256": parsed.sha256,
                    "account": parsed.account.username,
                    "posts_added": added,
                    "by_type": parsed.counts_by_type(),
                    "members_read": parsed.members_read,
                    "file_fingerprint": fingerprint(Path(path).name),
                },
            )
        )
        s.commit()
        return (
            ImportResult(
                "imported",
                imp.id,
                parsed.sha256,
                len(parsed.posts),
                added,
                present,
                parsed.counts_by_type(),
                parsed.invalid_records,
                parsed.duplicate_records,
            ),
            parsed,
        )
