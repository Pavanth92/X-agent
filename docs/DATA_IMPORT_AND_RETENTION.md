# Importing the X Archive, and Data Retention

## Import steps (account owner + laptop)

1. The account owner requests the archive on X: **Settings and privacy → Your account → Download an archive of your data**, completes X's password and verification steps themselves, and downloads the zip when X says it is ready.
2. Put the zip, unopened, in `..\lgo-imports\` (outside the Git repo).
3. Check it without importing:
   ```
   cd <repository folder>
   uv run lgo import-archive ..\lgo-imports\twitter-YYYY-MM-DD-XXXX.zip --dry-run
   ```
   This prints the account handle, archive SHA-256, post counts by type, invalid and duplicate records, and which files inside the zip were read.
4. Import:
   ```
   uv run lgo import-archive ..\lgo-imports\twitter-YYYY-MM-DD-XXXX.zip --handle your_handle
   ```
   The import is refused if the archive belongs to a different account. Re-running with the same zip does nothing.

## What is read, and what is never read

| Read | Never read |
|---|---|
| `data/tweets.js` / `data/tweets-partN.js` (the account's posts) | Direct messages, group DMs, contacts, IP audit, devices, connected apps, likes, followers/following, ad data, media files, the archive's HTML viewer |
| `data/account.js`: username, account id, display name, creation date only (email/phone in that file are dropped) | Anything else in the zip |
| `data/profile.js`: bio, website, location | |

Nothing in the zip is extracted to disk or executed.

## Where data goes

| Data | Location | In Git? |
|---|---|---|
| Original archive zip | `..\lgo-imports\` | No (outside the repo) |
| Own posts (originals, thread parts, quotes) | `data/lgo.db` → `source_items` with `origin = imported` | No (`data/` is gitignored) |
| Review files: most recent 300 originals, 100-post sample across all periods | `data/imports/lokesh_posts.jsonl`, `data/imports/lokesh_posts_sample.jsonl` | No |
| Import record (archive hash, counts, files read) | `imports` + `audit_log` tables | No |
| Reposts and replies to others | Counted only; not stored as Lokesh's voice | — |

Like and repost counts in the archive are **counts at export time**, labelled `likes_at_export` / `reposts_at_export`. They are not used to claim performance.

## Retention

- Keep the original zip only as long as needed to re-run an import; then move it to private storage or delete it. It contains DMs and other personal data that LGO never reads.
- Database backups go to `..\lgo-backups\` (outside Git). Take one before every migration.
- To remove imported posts, delete the import's rows (`source_items.import_id`) from the dashboard (planned) or ask for a scripted removal. The `audit_log` keeps the import id and hash, not the post text.
- Only posts and profile facts that vi approves enter the generation context (milestone 2 labelling and profile verification).
