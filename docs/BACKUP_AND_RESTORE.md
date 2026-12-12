# Backup and restore

## What is backed up

- **Database:** one self-contained `.db` file, integrity-checked when written. Made automatically before every migration (20 kept) and by hand with `lgo backup`.
- **Uploaded files:** `lgo backup` also copies new files to `lgo-backups\assets`. Automatic pre-migration backups do **not** copy uploads (migrations never touch them).
- **Not backed up:** `config\*.yaml` (in Git; commit or copy your own changes) and the models.

Backups stay on the same disk. Copy `lgo-backups` to another drive now and then.

## Back up

```powershell
uv run lgo backup --label weekly
```

## Restore

1. Stop the dashboard (Ctrl+C) and pause the task:

   ```powershell
   Disable-ScheduledTask -TaskName "LokeshGrowthOS-Tick"
   ```

2. Pick a file:

   ```powershell
   Get-ChildItem ..\lgo-backups\*.db | Sort-Object LastWriteTime
   ```

3. Restore it. Damaged files and files that are not this application's database are refused. The current database is saved first as `lgo-pre-restore-<time>.db`, so you can undo by restoring that file. Missing uploads are copied back; existing ones are never overwritten.

   ```powershell
   uv run lgo restore ..\lgo-backups\NAME.db --yes
   ```

4. Bring an older backup up to the current schema, then look at the dashboard:

   ```powershell
   uv run lgo init-db
   ```

5. Turn the task back on:

   ```powershell
   Enable-ScheduledTask -TaskName "LokeshGrowthOS-Tick"
   ```

## New computer or lost folder

Follow INSTALLATION steps 1 to 3, copy `lgo-backups` next to the new repository folder, then do step 3 and 4 above. Asset paths are resolved inside the new `data\assets` folder.

## Downgrading

Downgrades of the schema delete data (each migration file says what). Restore a backup instead.
