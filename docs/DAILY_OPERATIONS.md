# Daily operations in detail

Start with [OPERATIONS.md](OPERATIONS.md); this page explains the scheduled run.

Lokesh Growth OS can now run its research and drafting once a day on the laptop, on its own,
and show what happened on one page. **It never publishes.** Every post still waits in the
Review queue for a human decision.

## How a day works

1. Windows Task Scheduler runs `lgo tick` at logon and every 30 minutes. Each tick is short
   and nothing stays running in between, so the GPU is idle most of the day.
2. The tick reads the schedule from the database (set on the **Operations** page): on/off,
   time (IST) and days of the week. Changing the time never needs the Windows task touched.
3. When today is a scheduled day and the time has passed, the tick:
   - writes today's editorial plan (once per date);
   - queues today's run with the key `daily:YYYY-MM-DD` (a second tick, a restart or a
     dashboard click cannot queue it twice) and an optimiser check (`optimise:YYYY-MM-DD`);
   - runs the worker until the queue is empty (research → ranking → drafting → judging →
     editor → fact re-check → review queue);
   - unloads the model from the GPU (`keep_alive: 0`) and releases the run lock.
4. If the laptop was off or asleep at the run time, the run happens at the first tick later
   the same IST day. Earlier missed days are listed in the audit log and **not** replayed
   (no backlog flood).

The daily target, review-backlog limit and per-run topic limits in `config/automation.yaml`
still apply to every run.

## Status on the Operations page (`/ops`)

| Status | Meaning |
|---|---|
| scheduled | On, waiting for the next run time |
| running | A run holds the pipeline lock now |
| completed | Today's run finished |
| failed | The last run failed after all retries (error and fix shown) |
| paused | The schedule is off, or the stop switch is on |

The page also shows: next run, last successful run, whether the Windows trigger has been
seen in the last 45 minutes, failed and retrying jobs with their error and **How to fix**
advice, interrupted (stale) jobs, research items fetched today, strong opportunities,
fetched original articles, packages created today, drafts awaiting review, packages
awaiting creative assets, Ollama status and what is loaded in the GPU, today's local model
calls, tokens and average latency, and today's editorial plan.

Controls: save schedule, **Run now** (queued once per minute at most; it waits for the lock
if a run is already going), **Stop all automation / Resume automation**, **Retry** for a
failed job, **Regenerate today's plan**.

## Windows setup (one time)

```powershell
cd <repository folder>
powershell -ExecutionPolicy Bypass -File scripts\windows\install-lgo-task.ps1
```

Then open the dashboard (`uv run lgo serve`), go to **Operations**, tick **Run
automatically**, choose the time and days, and save.

The task (`LokeshGrowthOS-Tick`) runs as the logged-in user with normal rights and no stored
password, only while you are logged on. Settings: start when available (catches up after
sleep), never start a second copy while one is running, run on battery, stop after 2 hours.
Log: `..\lgo-logs\tick.log`.

Check / remove:

```powershell
Get-ScheduledTask -TaskName "LokeshGrowthOS-Tick" | Get-ScheduledTaskInfo
```

```powershell
Unregister-ScheduledTask -TaskName "LokeshGrowthOS-Tick" -Confirm:$false
```

Command-line equivalents: `uv run lgo schedule` (show), `uv run lgo schedule --enable --at
07:30 --days mon,tue,wed,thu,fri`, `uv run lgo schedule --disable`, `uv run lgo tick` (one
tick by hand).

## Reliability

- **Job state** is in SQLite (`jobs` table): status, attempts, last error, next run time.
- **Retries**: failed runs retry with exponential backoff. If the local model is not
  available the run waits 30 minutes before retrying; the job is never "completed" with
  fake output.
- **Stale jobs**: a job whose worker was killed (laptop shut down mid-run) keeps a
  30-minute lease; after it expires the next tick picks the job up again. The page lists
  such jobs.
- **No duplicates**: idempotency keys on queued jobs, one package per topic, and a
  database run lock (`app_locks`, 45-minute expiry so a crash cannot block forever).
- **Stop switch**: `automation_enabled` in `config/automation.yaml`. The dashboard button
  edits only that line (comments kept). Model output can never change it.

## Backup and restore

- Before any migration the database is copied automatically to
  `..\lgo-backups\lgo-auto-pre-migration-<rev>-<time>.db`
  (the last 20 automatic backups are kept). Each backup is integrity-checked.
- Manual backup: `uv run lgo backup --label before-change`.
- Restore (stop the dashboard and make sure no tick is running first; disable the Windows
  task for a moment if needed):

```powershell
uv run lgo restore ..\lgo-backups\<file>.db --yes
```

  Restore refuses damaged files and files that are not LGO databases, and first saves the
  current database as `lgo-pre-restore-<time>.db`, so a restore can be undone the same way.

## Migration 0005

Adds `app_locks`, `source_item_meta` (article text, publisher, dates, evidence level, story
key, duplicate link, signal and rank scores) and `editorial_plans`; adds `days_of_week`,
`heartbeat_at`, `last_success_at`, `last_status`, `last_error` to `schedules`; seeds the
`daily_content` schedule at 07:00 IST, all days, **disabled**. `source_items` is not
altered (its full-text triggers stay intact). Downgrade drops the three tables and columns
(destructive for that data).

## Research quality

- Original articles are fetched only from hosts listed under `article_fetch` in
  `config/sources.yaml`, only over https, only when robots.txt allows it, at most 6 per run,
  through the same safe fetcher (public IPs only, DNS pinning, redirect checks, size and
  time limits). X/Twitter hosts are rejected by the config validator. No X scraping.
- Text is extracted from `<article>`/`<main>`; navigation, scripts and footers are dropped.
  Publisher and publication date are kept with the item.
- Duplicate stories (same link, same title key or similar titles within 7 days) are
  linked; the copy with the stronger evidence is kept.
- Each item gets a signal (release, research, tool, discussion, other), an evidence level
  (headline, summary, article) and a rank score from relevance, timeliness and evidence.

## Research sources (Phase 2.4.1)

- **GitHub Changelog:** `github.blog` now redirects (301) to `blog.github.com`, which is the
  only host added, by exact name (`redirect_hosts`). Every hop is still https-only,
  allowlisted, DNS-pinned and checked for public IPs.
- **arXiv:** the search API on `export.arxiv.org` answers 403 to every query from this laptop,
  including arXiv's documented examples. The source uses arXiv's official daily feed,
  `rss.arxiv.org/rss/cs.AI`, instead. It is empty at weekends, and only complete items within
  the unchanged 2 MB cap are read if it grows past it.
- Each source has its own status (Operations and Research desk). Transient errors get one
  retry; refusals such as 403 get none. A failed source then waits 30 minutes, doubling, at
  most 20 hours, so a daily run always tries it again.
- Article fetching honours robots.txt `Crawl-delay` (arXiv asks for 15 s).

## Editor stage

After judging, each selected draft goes to an editor prompt (better hook, clarity,
structure, niche fit, no generic AI phrasing), then a separate fact re-check against the
source. The revision is kept only if it passes the deterministic checks, adds no new
numbers, adds no generic phrasing, the re-check says every fact is supported and the
meaning is the same. Otherwise the original is kept and the rejected revision and the
reason are stored. Both versions are visible on the Review page.

## Editorial plan

Each scheduled day gets a plan: strong opportunities, a format mix from the evidence
available (for example a paper breakdown only with a full article, at most one comparison
graphic and one video idea a day), niche allocation from the active strategy, and the
review/asset backlog. There is **no quota**: when evidence is weak it recommends fewer
pieces and says so ("light day"). If the local model is down, a rule-based plan is written
instead.

## Optimiser safeguard

The optimiser writes a new strategy version only when at least 5 new human reviews exist
since the active version started. Running the pipeline or the optimiser more often does not
move the strategy.

## Real Windows checks vs simulated tests

Simulated (pytest, temporary databases, fake model, mocked network, fake clock):
scheduling in IST and day filters, catch-up and missed days, duplicate prevention and the
run lock, stop switch, model-unavailable retry, stale job recovery, backup/restore and
refusal of damaged files, automatic backup before migration, migration 0005 up/down,
article extraction, allowlist and robots, deduplication and ranking, editor accept/reject,
fact re-check after edits, the editorial plan, optimiser safeguard, and the Operations page.

Real, on this laptop: migration of the live database to 0005 with its automatic backup,
a real `lgo tick` with the local model (see the delivery report for the outcome), the
scheduled task, registered on 2026-12-02 and run once through Task Scheduler (first run
completed, second tick clean), and live fetches of all three sources.

## Known limitations

- The task runs only while the user is logged on (no stored password by design). A laptop
  that stays asleep all day skips that day.
- A hidden PowerShell window may flash briefly when the task starts.
- Article fetching depends on publishers' HTML; some pages yield too little text and are
  marked "failed" (the item still works from its summary).
- The editor and re-check use the same small local model, so they can miss subtle errors;
  human review stays mandatory.
- Missed days are not replayed by design.
