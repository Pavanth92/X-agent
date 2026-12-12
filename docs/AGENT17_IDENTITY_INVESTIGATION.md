# Agent17 account identity: read-only investigation

Date: 2026-12-01. Scope: the shared copy of `twitter-growth-agents-share` (code + `agent17_history.json`).
Nothing was launched or modified. The browser profile was not opened, and no cookie, token or upload-staging file was read.

## Result: account identity UNKNOWN

| # | Question | Finding | Evidence |
|---|---|---|---|
| 1 | Configured browser profile path | `<folder containing agent17_verified_impression_machine.py>\browser_profile`, i.e. `os.path.join(BASE_DIR, "browser_profile")`, where `BASE_DIR` is the script's own directory. Passed to `Browser(profile_dir=PROFILE_DIR)` | `agent17_verified_impression_machine.py` L98, L100, L1454, L1645. `Browser` is defined in `browser_utils.py`, which was not supplied, so how it uses the path cannot be confirmed |
| 2 | Existing agent17 logs | Only `agent17_history.json` is present. Agent17 writes no log file of its own: it prints to the console. It also writes `posted_tweets.txt` (L101, L492–495) and QT ids through `state_store` (L1283, L1299, L1351, usually `state.json`). **Neither of those files is in the shared copy.** No `logs/` folder is present | Directory listing of the shared folder; code L487–514 are the only file writes in agent17 |
| 3 | Recorded logged-in handles | **None.** History entries have only `text, had_image, ts` (3,445 posts) and `tweet_id, author, qt_text, ts` (1,690 QTs). `author` is the account being quoted, not the account posting (L500–503; author and id come from the target's post link, L1276–1277). No `x.com/.../status` URLs. The strings `your_handle`, `your_handle` and `lokesh` appear 0 times. The only @mention is `@zerohedge`, inside one QT text. Agent17 has no own-handle setting (no `TWITTER_HANDLE` or handle variable) | Parsed `agent17_history.json`; grep of agent17 source |
| 4 | Do the logs establish an identity? | **No. UNKNOWN.** Nothing in the code or history names the posting account. Agent17 ships in the same package as agent7, which reads `TWITTER_HANDLE` from `.env`, but that file isn't supplied. Package B hard-codes `your_handle`, but that's a different set of agents (28–33) with separate profiles, so it says nothing about agent17's account | As above |
| 5 | Last recorded execution timestamp | Last post **2026-12-01T13:11:56.955258**; last QT 2026-12-01T12:55:04.117767; first entry 2026-11-18T23:15:37. The last day's counter shows 40 posts and 10 QTs. Timestamps come from naive `datetime.now()`, so **no timezone is recorded**. The copy in the project folder was written at 08:01 UTC today. Unless the source machine's clock was wrong, its local time must be at least UTC+5:11. That fits IST (13:11 IST = 07:41 UTC) but doesn't prove it | `agent17_history.json`; agent17 L457–458, L474; file mtime of the shared copy |
| 6 | Agent processes still active | **Cannot be determined from here.** The project folder is a static copy, and nothing was run on any machine. The history only shows activity up to 13:11:56 local time | n/a; commands below for vi |

## What would establish the identity (for vi, all read-only)
- `.env` on the machine that ran agent17: the `TWITTER_HANDLE` value, if set.
- `posted_tweets.txt` next to the script: the text of a recent line can be found on X by hand.
- Matching a recent post text, e.g. from 2026-12-01, against candidate profiles in your own browser.
- `LOGIN_ALERT.txt` or console output, if kept.

## Read-only process checks (run on the machine that runs the agents, in PowerShell)

```powershell
# 1. Python/agent processes and their command lines (agent scripts, launchers, Playwright Chromium)
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match 'agent\d+|vht20k|ms-playwright|browser_profile|start_agent|start_all_agents' } |
  Select-Object ProcessId, Name, CreationDate, CommandLine | Format-List

# 2. Console windows titled by the launchers (e.g. "SESSION 5 - SUPERVISOR")
Get-Process | Where-Object { $_.MainWindowTitle -match 'agent|SESSION|DASHBOARD' } |
  Select-Object Id, ProcessName, StartTime, MainWindowTitle

# 3. Dashboard listening on port 8765
Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue

# 4. Scheduled tasks or startup entries that could relaunch agents
Get-ScheduledTask | Where-Object { ($_.Actions.Execute + ' ' + $_.Actions.Arguments) -match 'python|\.bat|agent' } |
  Select-Object TaskPath, TaskName, State
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" -ErrorAction SilentlyContinue

# 5. When agent17's history was last written (path: wherever the agents folder is)
Get-ChildItem -Path "$env:USERPROFILE" -Recurse -Filter agent17_history.json -ErrorAction SilentlyContinue |
  Select-Object FullName, LastWriteTime
```

These commands only list. If any agent shows up, closing its console window stops it. The `.bat` launchers restart agents in a loop (`goto loop`), so close the launcher window, not just Python.

## Not examined, on purpose
- `browser_profile/` contents (would require opening the profile).
- `/mnt/project-files/uploads/.incoming/` (10 upload-staging folders created 08:00–08:05 UTC today, probably the rest of the shared upload. Not opened, because they may contain profile files).
