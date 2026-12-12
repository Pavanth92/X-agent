"""Command-line entry point (`uv run lgo ...`). Subcommands are added per component."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence

from lgo import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lgo", description="Lokesh Growth OS")
    parser.add_argument("--version", action="version", version=f"lgo {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.add_parser("init-db", help="create or upgrade the local SQLite database")
    sub.add_parser("serve", help="start the dashboard on http://127.0.0.1 (loopback only)")
    worker = sub.add_parser("worker", help="process queued jobs, then exit")
    worker.add_argument("--once", action="store_true", help="process at most one job")
    imp = sub.add_parser(
        "import-archive", help="import the official X data archive zip (read-only)"
    )
    imp.add_argument("zip", help="path to twitter-YYYY-MM-DD-….zip (keep it outside the repo)")
    imp.add_argument(
        "--handle", default=os.getenv("LGO_X_HANDLE", "your_handle"), help="expected account handle"
    )
    imp.add_argument("--dry-run", action="store_true", help="validate and summarise only")
    bench = sub.add_parser("bench", help="benchmark local Ollama models (see docs)")
    bench.add_argument("models", nargs="+", help="Ollama model tags, e.g. qwen3:4b")
    bench.add_argument("--runs", type=int, default=10)
    sub.add_parser("tick", help="daily operations tick (run by Windows Task Scheduler)")
    sub.add_parser("supervise", help="run the always-on supervisor (Ctrl+C to stop)")
    sch = sub.add_parser("schedule", help="show or change the daily schedule")
    sch.add_argument("--enable", action="store_true")
    sch.add_argument("--disable", action="store_true")
    sch.add_argument("--at", help="run time HH:MM in IST")
    sch.add_argument("--days", help="e.g. mon,tue,wed,thu,fri")
    bk = sub.add_parser("backup", help="back up the database (outside Git)")
    bk.add_argument("--label", default="manual")
    rs = sub.add_parser("restore", help="restore the database from a backup file")
    rs.add_argument("file")
    rs.add_argument("--yes", action="store_true", help="confirm replacing the live database")
    return parser


def _tick() -> int:
    from lgo.core.redact import configure_logging
    from lgo.ops.scheduler import tick
    from lgo.runtime import build_runtime

    configure_logging()
    rt = build_runtime()
    r = tick(rt)
    print(
        f"tick: {r.status} queued={r.queued} jobs={r.jobs_run} stale={r.stale_recovered} missed={r.missed} {r.message}"
    )
    return 1 if r.failed else 0


def _supervise() -> int:
    import signal
    import threading

    from lgo.core.redact import configure_logging
    from lgo.operator.supervisor import supervise
    from lgo.runtime import build_runtime

    configure_logging()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    code = supervise(build_runtime(), stop)
    if code == 3:
        print("another supervisor is running")
    return code


def _schedule(args: argparse.Namespace) -> int:
    from lgo.core.time import utcnow
    from lgo.ops.scheduler import get_schedule, next_run, update_schedule
    from lgo.runtime import build_runtime

    rt = build_runtime()
    enabled = True if args.enable else (False if args.disable else None)
    if enabled is not None or args.at or args.days:
        update_schedule(rt.sf, enabled=enabled, at=args.at, days=args.days)
    sch = get_schedule(rt.sf)
    nr = next_run(sch, utcnow())
    print(
        f"enabled={sch.enabled} at={sch.daily_at_ist} IST days={sch.days_of_week} last={sch.last_slot} next={nr}"
    )
    return 0


def _backup(label: str) -> int:
    from lgo.core.config import get_settings
    from lgo.ops.backup import backup_assets, backup_db

    s = get_settings()
    print(f"backup written: {backup_db(s.db_path, s.backup_dir, label)}")
    print(f"uploaded files copied: {backup_assets(s.data_dir / 'assets', s.backup_dir)}")
    return 0


def _restore(file: str, yes: bool) -> int:
    from pathlib import Path

    from lgo.core.config import get_settings
    from lgo.ops.backup import BackupError, restore_assets, restore_db, run_in_progress

    if not yes:
        print(
            "Refusing to replace the live database without --yes. Stop the dashboard and any running tick first."
        )
        return 2
    s = get_settings()
    if run_in_progress(s.db_path):
        print("A run is in progress. Wait for it to finish, then restore.")
        return 3
    try:
        safety = restore_db(Path(file), s.db_path, s.backup_dir)
    except BackupError as exc:
        print(f"Not restored: {exc}")
        return 2
    print(f"uploaded files restored: {restore_assets(s.backup_dir, s.data_dir / 'assets')}")
    print(f"restored {file}; the previous database was saved to {safety}")
    return 0


def _serve() -> int:
    import uvicorn

    from lgo.api.app import create_app
    from lgo.runtime import build_runtime

    rt = build_runtime()
    print(f"dashboard: http://127.0.0.1:{rt.settings.port}/  (Ctrl+C to stop)")
    uvicorn.run(
        create_app(rt),
        host="127.0.0.1",  # never configurable: loopback only
        port=rt.settings.port,
        proxy_headers=False,
        server_header=False,
        log_level="info",
    )
    return 0


def _import_archive(zip_path: str, handle: str, dry_run: bool) -> int:
    from pathlib import Path

    from lgo.importers.x_archive import (
        ArchiveError,
        export_review_files,
        import_archive,
        read_archive,
    )
    from lgo.runtime import build_runtime

    path = Path(zip_path)
    try:
        if dry_run:
            parsed = read_archive(path)
            print(f"account: @{parsed.account.username}  sha256: {parsed.sha256}")
            print(f"posts: {len(parsed.posts)}  by type: {parsed.counts_by_type()}")
            print(f"invalid: {parsed.invalid_records}  duplicates: {parsed.duplicate_records}")
            print(f"files read: {parsed.members_read}  files ignored: {parsed.members_ignored}")
            return 0
        rt = build_runtime()
        result, parsed = import_archive(rt.sf, path, expected_handle=handle)
    except ArchiveError as exc:
        print(f"import refused: {exc}")
        return 2
    files = export_review_files(parsed, rt.settings.data_dir / "imports")
    print(f"{result.status}: {result.posts_added} posts added")
    print(f"already present: {result.posts_already_present}  by type: {result.by_type}")
    print(f"invalid: {result.invalid_records}  duplicates: {result.duplicate_records}")
    for name, file in files.items():
        print(f"{name}: {file}")
    return 0


def _worker(once: bool) -> int:
    from lgo.core.redact import configure_logging
    from lgo.ops.scheduler import run_queue
    from lgo.runtime import build_runtime

    configure_logging()
    rt = build_runtime()
    state, results = run_queue(rt, 1 if once else 50)
    if state != "ran":
        print("automation is stopped" if state == "paused" else "another run is in progress")
        return 3
    for r in results:
        print(f"job {r.job_id}: {r.status}" + (f" ({r.error})" if r.error else ""))
    if not results:
        print("no jobs to run")
    return 1 if any(r.status == "failed" for r in results) else 0


def _init_db() -> int:
    from lgo.core.config import get_settings
    from lgo.db.migrate import upgrade_to_head
    from lgo.db.session import journal_mode, make_engine

    settings = get_settings()
    backup = upgrade_to_head(settings.db_path, settings.backup_dir)
    if backup:
        print(f"backed up before migrating: {backup}")
    engine = make_engine(settings.db_path)
    print(f"database ready: {settings.db_path} (journal_mode={journal_mode(engine)})")
    engine.dispose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "init-db":
        return _init_db()
    if args.command == "serve":
        return _serve()
    if args.command == "worker":
        return _worker(args.once)
    if args.command == "import-archive":
        return _import_archive(args.zip, args.handle, args.dry_run)
    if args.command == "tick":
        return _tick()
    if args.command == "supervise":
        return _supervise()
    if args.command == "schedule":
        return _schedule(args)
    if args.command == "backup":
        return _backup(args.label)
    if args.command == "restore":
        return _restore(args.file, args.yes)
    if args.command == "bench":
        from lgo.bench import run_bench

        return run_bench(args.models, runs=args.runs)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
