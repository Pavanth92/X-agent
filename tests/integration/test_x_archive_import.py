"""Tests for the official-X-archive importer.

All archives here are SYNTHETIC test fixtures built in code. They use the handle
`synthetic_test_user` and obviously fake text, and are never Lokesh's data.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.db.models import AuditLog, Import, SourceItem
from lgo.importers.x_archive import (
    ArchiveError,
    PostType,
    export_review_files,
    import_archive,
    read_archive,
    representative_sample,
)

HANDLE = "synthetic_test_user"
OWN_ID = "1000"
DM_CANARY = "DM-CANARY-MUST-NEVER-BE-READ"
EMAIL_CANARY = "canary-email@example.invalid"


def ytd(name: str, records: list) -> str:
    return f"window.YTD.{name}.part0 = " + json.dumps(records, indent=1)


def tweet(id_: str, text: str, when: str = "Mon Jan 06 10:00:00 +0000 2025", **extra) -> dict:
    t = {
        "id_str": id_,
        "full_text": text,
        "created_at": when,
        "lang": "en",
        "favorite_count": "3",
        "retweet_count": "1",
        "entities": {"urls": [], "hashtags": [], "user_mentions": []},
    }
    t.update(extra)
    return {"tweet": t}


def build_archive(
    path: Path, *, handle: str = HANDLE, tweets_part0=None, tweets_part1=None, extra_members=None
) -> Path:
    part0 = (
        tweets_part0
        if tweets_part0 is not None
        else [
            tweet("1", "SYNTHETIC original post one &amp; more", "Mon Jan 06 10:00:00 +0000 2025"),
            tweet("2", "RT @someone: SYNTHETIC repost", "Tue Jan 07 10:00:00 +0000 2025"),
            tweet(
                "3",
                "@other SYNTHETIC reply to someone else",
                "Wed Jan 08 10:00:00 +0000 2025",
                in_reply_to_status_id_str="900",
                in_reply_to_user_id_str="555",
                in_reply_to_screen_name="other",
            ),
            tweet(
                "4",
                "SYNTHETIC thread continuation",
                "Thu Jan 09 10:00:00 +0000 2025",
                in_reply_to_status_id_str="1",
                in_reply_to_user_id_str=OWN_ID,
                in_reply_to_screen_name=handle,
            ),
            tweet(
                "5",
                "SYNTHETIC quote post https://t.co/x",
                "Fri Jan 10 10:00:00 +0000 2025",
                entities={
                    "urls": [{"expanded_url": "https://x.com/someone/status/123"}],
                    "hashtags": [],
                    "user_mentions": [],
                },
            ),
            {"tweet": {"id_str": "bad", "full_text": "", "created_at": "not a date"}},  # invalid
        ]
    )
    part1 = (
        tweets_part1
        if tweets_part1 is not None
        else [
            tweet(
                "6",
                "SYNTHETIC older post with image",
                "Sun Mar 03 08:00:00 +0000 2024",
                entities={
                    "urls": [],
                    "hashtags": [{"text": "test"}],
                    "user_mentions": [],
                    "media": [{"type": "photo"}],
                },
            ),
            tweet(
                "1", "SYNTHETIC original post one &amp; more", "Mon Jan 06 10:00:00 +0000 2025"
            ),  # duplicate
        ]
    )
    account = [
        {
            "account": {
                "email": EMAIL_CANARY,
                "phoneNumber": "+10000000000",
                "username": handle,
                "accountId": OWN_ID,
                "accountDisplayName": "Synthetic",
                "createdAt": "2020-01-01T00:00:00.000Z",
            }
        }
    ]
    profile = [
        {
            "profile": {
                "description": {
                    "bio": "SYNTHETIC bio",
                    "website": "https://example.invalid",
                    "location": "Testland",
                }
            }
        }
    ]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data/manifest.js", "window.__THAR_CONFIG = {}")
        zf.writestr("data/account.js", ytd("account", account))
        zf.writestr("data/profile.js", ytd("profile", profile))
        zf.writestr("data/tweets.js", ytd("tweets", part0))
        zf.writestr("data/tweets-part1.js", ytd("tweets", part1).replace("part0", "part1"))
        zf.writestr("data/direct-messages.js", ytd("direct_messages", [{"text": DM_CANARY}]))
        zf.writestr("data/tweets_media/1-abc.jpg", b"\xff\xd8 not really an image")
        zf.writestr("Your archive.html", "<script>alert('never executed')</script>")
        for name, data in (extra_members or {}).items():
            zf.writestr(name, data)
    return path


def test_parses_types_dedupes_and_sorts(tmp_path: Path) -> None:
    parsed = read_archive(build_archive(tmp_path / "a.zip"))
    assert parsed.account.username == HANDLE
    assert parsed.profile is not None and parsed.profile.bio == "SYNTHETIC bio"
    by_id = {p.id: p for p in parsed.posts}
    assert by_id["1"].type == PostType.ORIGINAL and by_id["1"].text.endswith(
        "& more"
    )  # HTML unescaped
    assert by_id["2"].type == PostType.REPOST
    assert by_id["3"].type == PostType.REPLY
    assert by_id["4"].type == PostType.THREAD_PART
    assert by_id["5"].type == PostType.QUOTE
    assert by_id["6"].has_media and by_id["6"].hashtags == ("test",)
    assert parsed.invalid_records == 1 and parsed.duplicate_records == 1
    assert [p.id for p in parsed.posts] == ["6", "1", "2", "3", "4", "5"]  # chronological
    assert all(p.created_at.tzinfo is not None for p in parsed.posts)


def test_only_allowlisted_members_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real_open = zipfile.ZipFile.open

    def spy(self, name, *a, **k):
        opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return real_open(self, name, *a, **k)

    archive = build_archive(tmp_path / "a.zip")  # build first: writing also uses ZipFile.open
    monkeypatch.setattr(zipfile.ZipFile, "open", spy)
    parsed = read_archive(archive)
    assert set(opened) == {
        "data/account.js",
        "data/profile.js",
        "data/tweets.js",
        "data/tweets-part1.js",
    }
    assert parsed.members_ignored == 4  # manifest, DMs, media, html


def test_private_account_fields_are_dropped(tmp_path: Path) -> None:
    parsed = read_archive(build_archive(tmp_path / "a.zip"))
    dumped = parsed.account.model_dump_json()
    assert EMAIL_CANARY not in dumped and "phone" not in dumped.lower()


def test_import_stores_own_words_only_and_is_idempotent(
    tmp_path: Path, session_factory: sessionmaker[Session]
) -> None:
    archive = build_archive(tmp_path / "a.zip")
    result, _ = import_archive(session_factory, archive, expected_handle=HANDLE)
    assert (
        result.status == "imported" and result.posts_added == 4
    )  # 1, 4, 5, 6 (no repost, no reply)

    again, _ = import_archive(session_factory, archive, expected_handle=HANDLE)
    assert again.status == "already_imported" and again.posts_added == 0

    with session_factory() as s:
        items = list(s.scalars(select(SourceItem)))
        imports = list(s.scalars(select(Import)))
        audit = list(s.scalars(select(AuditLog).where(AuditLog.action == "import.x_archive")))
    assert sorted(i.external_id for i in items) == ["1", "4", "5", "6"]
    assert all(i.origin == "imported" and i.untrusted for i in items)
    assert (
        len(imports) == 1
        and imports[0].kind == "x_archive"
        and imports[0].content_hash == result.archive_sha256
    )
    assert len(audit) == 1
    blob = " ".join(i.text for i in items) + json.dumps(audit[0].detail)
    assert DM_CANARY not in blob and EMAIL_CANARY not in blob


def test_newer_archive_adds_only_new_posts(
    tmp_path: Path, session_factory: sessionmaker[Session]
) -> None:
    import_archive(session_factory, build_archive(tmp_path / "a.zip"), expected_handle=HANDLE)
    newer = build_archive(
        tmp_path / "b.zip",
        tweets_part1=[
            tweet("6", "SYNTHETIC older post with image", "Sun Mar 03 08:00:00 +0000 2024"),
            tweet("7", "SYNTHETIC newer post", "Mon Feb 03 10:00:00 +0000 2025"),
        ],
    )
    result, _ = import_archive(session_factory, newer, expected_handle=HANDLE)
    assert (
        result.status == "imported"
        and result.posts_added == 1
        and result.posts_already_present == 4
    )


def test_wrong_account_is_refused(tmp_path: Path, session_factory: sessionmaker[Session]) -> None:
    archive = build_archive(tmp_path / "a.zip", handle="someone_else")
    with pytest.raises(ArchiveError, match="someone_else"):
        import_archive(session_factory, archive, expected_handle=HANDLE)
    with session_factory() as s:
        assert s.scalars(select(SourceItem)).first() is None


@pytest.mark.parametrize(
    ("builder", "message"),
    [
        (lambda p: p.write_bytes(b"not a zip"), "not a zip"),
        (lambda p: zipfile.ZipFile(p, "w").writestr("hello.txt", "x"), "account.js not found"),
    ],
)
def test_non_archives_are_refused(tmp_path: Path, builder, message: str) -> None:
    path = tmp_path / "x.zip"
    builder(path)
    with pytest.raises(ArchiveError, match=message):
        read_archive(path)


def test_bad_js_prefix_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "evil.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "data/account.js", "fetch('https://evil.invalid'); window.YTD.account.part0 = []"
        )
        zf.writestr("data/tweets.js", "window.YTD.tweets.part0 = []")
    with pytest.raises(ArchiveError, match="prefix"):
        read_archive(path)


def test_zip_bomb_member_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "data/account.js",
            ytd("account", [{"account": {"username": HANDLE, "accountId": OWN_ID}}]),
        )
        zf.writestr("data/tweets.js", "window.YTD.tweets.part0 = [" + " " * 5_000_000 + "]")
    with pytest.raises(ArchiveError, match="compression ratio"):
        read_archive(path)


def test_review_files_selection(tmp_path: Path) -> None:
    posts = [
        tweet(
            str(10 + i),
            f"SYNTHETIC post {i}",
            f"Mon Jan 06 10:{i // 60:02d}:{i % 60:02d} +0000 2025",
        )
        for i in range(450)
    ]
    parsed = read_archive(build_archive(tmp_path / "big.zip", tweets_part0=posts, tweets_part1=[]))
    files = export_review_files(parsed, tmp_path / "out")
    recent = [json.loads(line) for line in files["recent"].read_text(encoding="utf-8").splitlines()]
    sample = [json.loads(line) for line in files["sample"].read_text(encoding="utf-8").splitlines()]
    assert len(recent) == 300 and recent[-1]["id"] == "459"
    assert len(sample) == 100 and sample[0]["id"] == "10" and sample[-1]["id"] == "459"
    assert representative_sample(parsed) == representative_sample(parsed)  # deterministic
    assert "likes_at_export" in recent[0]  # labelled as export-time counts, not performance
