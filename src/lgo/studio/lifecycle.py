"""Content package lifecycle after review: assets, scheduling suggestions, manual publishing.

planned → (planner) saved_for_later | rejected_by_planner | in_review
in_review → (human) approved → awaiting_assets (brief without asset) | ready
awaiting_assets → (a person approved the visual for every brief) ready
ready → (human records the URL after posting by hand) published
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import IST, ensure_utc, utcnow
from lgo.creative.production import allowed_slots, required_slots
from lgo.creative.quality import (
    ImageInfo,
    ReviewInput,
    ReviewOutcome,
    assess_review,
    automatic_checks,
    has_location_data,
    image_info,
)
from lgo.db.models import (
    AuditLog,
    ContentPackage,
    CreativeAsset,
    CreativeBrief,
    Publication,
    SourceItem,
    Topic,
    TopicItem,
)
from lgo.experiments import metrics as m
from lgo.research.enrich import source_text_for

MAX_ASSET_BYTES = 10 * 1024 * 1024
MAX_VIDEO_BYTES = 50 * 1024 * 1024
MP4_BRANDS = (b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ")
DEFAULT_SLOTS_IST = (time(9, 30), time(13, 0), time(19, 30))
MIN_SPACING = timedelta(hours=3)
SIGNATURES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}
EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "video/mp4": "mp4",
}


def sniff_image(data: bytes) -> str | None:
    """Return the MIME type from magic bytes, or None. Never trusts the file name."""
    for mime, sigs in SIGNATURES.items():
        if any(data.startswith(sig) for sig in sigs):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def sniff_media(data: bytes) -> str | None:
    """Images as above, plus MP4 (ftyp box at the start)."""
    if (mime := sniff_image(data)) is not None:
        return mime
    if data[4:8] == b"ftyp" and data[8:12] in MP4_BRANDS:
        return "video/mp4"
    return None


def after_review(
    sf: sessionmaker[Session], draft_id: str, approved: bool, *, actor: str = "human"
) -> str | None:
    """Move the package whose primary draft was just decided. Returns the new status."""
    with sf() as s:
        pkg = s.scalar(select(ContentPackage).where(ContentPackage.primary_draft_id == draft_id))
        if pkg is None or pkg.status != "in_review":
            return None
        if not approved:
            pkg.status = "rejected"
        else:
            pkg.status = "awaiting_assets" if missing_visuals(s, pkg.id) else "ready"
            if pkg.status == "ready":
                pkg.suggested_time = suggest_time(s)
        s.add(AuditLog(actor=actor, action=f"package.{pkg.status}", target=pkg.id, detail={}))
        s.commit()
        return pkg.status


def suggest_time(s: Session, now: datetime | None = None) -> datetime:
    """Next default IST slot at least MIN_SPACING away from other ready/scheduled packages.

    A suggestion only; the owner posts manually whenever they like. Timing preferences
    learned from data are shown in Analytics but not applied here until there is enough
    evidence (see docs/CONTENT_STUDIO.md).
    """
    now_utc = ensure_utc(now or utcnow())
    taken = [
        ensure_utc(t)
        for t in s.scalars(
            select(ContentPackage.suggested_time).where(
                ContentPackage.status.in_(("ready", "awaiting_assets")),
                ContentPackage.suggested_time.is_not(None),
            )
        )
        if t is not None
    ]
    day = now_utc.astimezone(IST).date()
    for d in range(0, 14):
        for slot in DEFAULT_SLOTS_IST:
            cand = datetime.combine(day + timedelta(days=d), slot, tzinfo=IST).astimezone(UTC)
            if cand <= now_utc + timedelta(minutes=30):
                continue
            if all(abs(cand - t) >= MIN_SPACING for t in taken):
                return cand.replace(tzinfo=None)
    return (now_utc + timedelta(days=1)).replace(tzinfo=None)


def package_source_text(s: Session, pkg: ContentPackage) -> str:
    """The text every fact in this package is checked against."""
    item = s.scalar(
        select(SourceItem)
        .join(TopicItem, TopicItem.source_item_id == SourceItem.id)
        .where(TopicItem.topic_id == pkg.topic_id)
    )
    return source_text_for(s, item) if item else ""


def missing_visuals(s: Session, package_id: str) -> list[str]:
    """Uploads that still need a person's approval, in words. Empty = visuals complete."""
    out = []
    for b in s.scalars(
        select(CreativeBrief).where(
            CreativeBrief.package_id == package_id, CreativeBrief.status != "discarded"
        )
    ):
        done = set(
            s.scalars(
                select(CreativeAsset.slot).where(
                    CreativeAsset.brief_id == b.id, CreativeAsset.status == "approved"
                )
            )
        )
        kind = b.kind.replace("_", " ")
        for slot in required_slots(b.kind, b.spec or {}):
            if slot not in done:
                out.append(f"{kind} slide {slot}" if b.kind == "carousel" else kind)
    return out


def refresh_ready(s: Session, pkg: ContentPackage) -> None:
    """Keep an approved package's status in step with its visuals."""
    if pkg.status not in ("awaiting_assets", "ready"):
        return
    if missing_visuals(s, pkg.id):
        pkg.status, pkg.suggested_time = "awaiting_assets", None
    elif pkg.status == "awaiting_assets":
        pkg.status, pkg.suggested_time = "ready", suggest_time(s)


def attach_asset(
    sf: sessionmaker[Session],
    package_id: str,
    data: bytes,
    *,
    assets_dir: Path,
    brief_id: str | None = None,
    provider: str = "manual",
    settings: dict | None = None,
    alt_text: str | None = None,
    slot: int = 0,
) -> str:
    """Store one uploaded file as the next version. It is used only after review_asset()."""
    if not data:
        raise ValueError("empty file")
    mime = sniff_media(data)
    if mime is None:
        raise ValueError("only PNG, JPEG, GIF or WebP images, or MP4 video, are accepted")
    video = mime == "video/mp4"
    if len(data) > (MAX_VIDEO_BYTES if video else MAX_ASSET_BYTES):
        raise ValueError(f"file is larger than {50 if video else 10} MB")
    provider = (provider or "manual").strip()[:40] or "manual"
    digest = hashlib.sha256(data).hexdigest()
    with sf() as s:
        pkg = s.get(ContentPackage, package_id)
        if pkg is None:
            raise LookupError("package not found")
        if pkg.status in ("published", "rejected", "rejected_by_planner"):
            raise ValueError(f"cannot attach assets to a {pkg.status} package")
        brief = None
        if brief_id:
            brief = s.get(CreativeBrief, brief_id)
            if brief is None or brief.package_id != package_id:
                raise LookupError("brief not found for this package")
            if brief.status == "discarded":
                raise ValueError("this brief was discarded")
            if slot not in allowed_slots(brief.kind, brief.spec or {}):
                raise ValueError("no such slide or slot in this brief")
        info = ImageInfo(None, None) if video else image_info(data, mime)
        asset_type = "video" if video else ("animated_image" if info.animated else "image")
        alt = alt_text or (brief.spec.get("alt_text") if brief else None)
        checks = automatic_checks(info, asset_type, brief.kind if brief else None, slot, alt)
        if not video and has_location_data(data):
            checks["warnings"].append("the file may contain location or camera data; re-export it")
        version = 1 + (
            s.scalar(
                select(func.max(CreativeAsset.version)).where(
                    CreativeAsset.package_id == package_id,
                    CreativeAsset.brief_id == brief_id
                    if brief_id
                    else CreativeAsset.brief_id.is_(None),
                    CreativeAsset.slot == slot,
                )
            )
            or 0
        )
        folder = assets_dir / package_id
        folder.mkdir(parents=True, exist_ok=True)
        # name from the content hash, never from the upload
        path = folder / f"{digest[:32]}.{EXT[mime]}"
        path.write_bytes(data)
        asset = CreativeAsset(
            package_id=package_id,
            brief_id=brief_id,
            provider=provider,
            generation_settings=settings or {},
            file_path=str(path),
            sha256=digest,
            mime=mime,
            bytes=len(data),
            alt_text=alt,
            asset_type=asset_type,
            slot=slot,
            version=version,
            width=info.width,
            height=info.height,
            status="pending",
            checks=checks,
        )
        s.add(asset)
        if brief is not None:
            brief.status = "asset_attached"
        s.flush()
        s.add(
            AuditLog(
                actor="human",
                action="asset.attach",
                target=asset.id,
                detail={
                    "package_id": package_id,
                    "provider": provider,
                    "sha256": digest,
                    "version": version,
                    "slot": slot,
                },
            )
        )
        s.commit()
        return asset.id


def review_asset(
    sf: sessionmaker[Session], asset_id: str, rv: ReviewInput, *, approve: bool
) -> ReviewOutcome:
    """A person's visual decision. Approval needs the whole checklist; the previous approved
    version in the same slot is then marked replaced (never deleted)."""
    with sf() as s:
        a = s.get(CreativeAsset, asset_id)
        if a is None:
            raise LookupError("asset not found")
        if a.status != "pending":
            raise ValueError(f"this version is already {a.status}; upload a new version instead")
        pkg = s.get(ContentPackage, a.package_id)
        assert pkg is not None
        if pkg.status in ("published", "rejected", "rejected_by_planner"):
            raise ValueError(f"cannot review assets of a {pkg.status} package")
        brief = s.get(CreativeBrief, a.brief_id) if a.brief_id else None
        out = assess_review(
            rv,
            a.checks or {},
            brief.kind if brief else None,
            (brief.spec or {}) if brief else {},
            package_source_text(s, pkg),
            a.slot,
        )
        if approve and not out.approved:
            return out
        a.status = "approved" if approve else "rejected"
        a.reviewed_at = utcnow().replace(tzinfo=None)
        a.review = {
            "answers": {k: v for k, v in rv.answers.items() if v},
            "visible_text": rv.visible_text[:1000],
            "no_text": rv.no_text,
            "notes": rv.notes[:500],
            "warnings": out.warnings,
        }
        if approve:
            for old in s.scalars(
                select(CreativeAsset).where(
                    CreativeAsset.package_id == a.package_id,
                    CreativeAsset.brief_id == a.brief_id
                    if a.brief_id
                    else CreativeAsset.brief_id.is_(None),
                    CreativeAsset.slot == a.slot,
                    CreativeAsset.status == "approved",
                    CreativeAsset.id != a.id,
                )
            ):
                old.status = "replaced"
        s.flush()
        refresh_ready(s, pkg)
        s.add(
            AuditLog(
                actor="human",
                action=f"asset.{a.status}",
                target=a.id,
                detail={"package_id": pkg.id, "version": a.version, "package_status": pkg.status},
            )
        )
        s.commit()
        return out


def withdraw_asset(sf: sessionmaker[Session], asset_id: str) -> None:
    """Take back an approval (the package waits for its visual again)."""
    with sf() as s:
        a = s.get(CreativeAsset, asset_id)
        if a is None:
            raise LookupError("asset not found")
        pkg = s.get(ContentPackage, a.package_id)
        assert pkg is not None
        if a.status != "approved" or pkg.status == "published":
            raise ValueError("only an approved asset of an unpublished package can be withdrawn")
        a.status = "rejected"
        s.flush()
        refresh_ready(s, pkg)
        s.add(AuditLog(actor="human", action="asset.withdraw", target=a.id, detail={}))
        s.commit()


def discard_brief(sf: sessionmaker[Session], brief_id: str) -> None:
    """Post without this visual (or video)."""
    with sf() as s:
        brief = s.get(CreativeBrief, brief_id)
        if brief is None:
            raise LookupError("brief not found")
        pkg = s.get(ContentPackage, brief.package_id)
        assert pkg is not None
        if pkg.status == "published":
            raise ValueError("the package is already published")
        brief.status = "discarded"
        pkg.needs_asset = bool(
            s.scalar(
                select(CreativeBrief.id).where(
                    CreativeBrief.package_id == pkg.id,
                    CreativeBrief.status != "discarded",
                    CreativeBrief.id != brief.id,
                )
            )
        )
        s.flush()
        refresh_ready(s, pkg)
        s.add(AuditLog(actor="human", action="brief.discard", target=brief.id, detail={}))
        s.commit()


def mark_brief_handed_off(sf: sessionmaker[Session], brief_id: str) -> None:
    with sf() as s:
        brief = s.get(CreativeBrief, brief_id)
        if brief is None:
            raise LookupError("brief not found")
        if brief.status == "draft":
            brief.status = "handed_off"
            s.commit()


def mark_published(
    sf: sessionmaker[Session],
    package_id: str,
    pub: m.PublicationInput,
    metrics: m.MetricsInput,
    *,
    handle: str,
) -> str:
    with sf() as s:
        pkg = s.get(ContentPackage, package_id)
        if pkg is None:
            raise LookupError("package not found")
        if pkg.status != "ready":
            raise ValueError("only packages that are ready can be marked as published")
        # Packages made ready before visual approval existed are checked here too.
        if missing := missing_visuals(s, pkg.id):
            raise ValueError("a visual still needs your approval: " + ", ".join(missing))
        draft_id = pkg.primary_draft_id
    if draft_id is None:
        raise ValueError("package has no approved post")
    pub_id = m.record_publication(sf, draft_id, pub, metrics, handle=handle)
    with sf() as s:
        pkg = s.get(ContentPackage, package_id)
        row = s.get(Publication, pub_id)
        assert pkg is not None and row is not None
        row.package_id = package_id
        pkg.status = "published"
        s.commit()
    return pub_id


def record_for_draft(
    sf: sessionmaker[Session],
    draft_id: str,
    pub: m.PublicationInput,
    metrics: m.MetricsInput,
    *,
    handle: str,
) -> str:
    """Record a publication from the Performance page. A draft that belongs to a package must
    pass the package's own checks (visual approval); other drafts are recorded directly."""
    with sf() as s:
        pkg_id = s.scalar(
            select(ContentPackage.id).where(ContentPackage.primary_draft_id == draft_id)
        )
    if pkg_id is not None:
        return mark_published(sf, pkg_id, pub, metrics, handle=handle)
    return m.record_publication(sf, draft_id, pub, metrics, handle=handle)


def resolve_asset(stored: str, assets_dir: Path) -> Path | None:
    """The file of an asset inside assets_dir, also after the data folder was moved."""
    root = assets_dir.resolve()
    old = Path(stored)
    for cand in (old, root / old.parent.name / old.name):
        path = cand.resolve()
        if root in path.parents and path.is_file():
            return path
    return None


def flag_publication(sf: sessionmaker[Session], publication_id: str, flag: str | None) -> None:
    if flag not in (None, "inaccurate", "misleading"):
        raise ValueError("flag must be inaccurate, misleading or empty")
    with sf() as s:
        row = s.get(Publication, publication_id)
        if row is None:
            raise LookupError("publication not found")
        row.quality_flag = flag
        s.add(
            AuditLog(
                actor="human",
                action="publication.flag",
                target=publication_id,
                detail={"flag": flag},
            )
        )
        s.commit()


def redraft_saved(sf: sessionmaker[Session], package_id: str) -> None:
    """Send a saved-for-later idea back to the queue: its topic is drafted on the next run."""
    with sf() as s:
        pkg = s.get(ContentPackage, package_id)
        if pkg is None or pkg.status != "saved_for_later":
            raise ValueError("only saved-for-later ideas can be re-queued")
        topic = s.get(Topic, pkg.topic_id)
        if topic is not None:
            topic.status = "new"
        s.add(
            AuditLog(
                actor="human",
                action="package.requeue",
                target=pkg.id,
                detail={"topic_id": pkg.topic_id},
            )
        )
        s.delete(pkg)
        s.commit()


def discard_saved(sf: sessionmaker[Session], package_id: str) -> None:
    with sf() as s:
        pkg = s.get(ContentPackage, package_id)
        if pkg is None or pkg.status != "saved_for_later":
            raise ValueError("only saved-for-later ideas can be discarded")
        pkg.status = "rejected_by_planner"
        s.add(AuditLog(actor="human", action="package.discard", target=pkg.id, detail={}))
        s.commit()
