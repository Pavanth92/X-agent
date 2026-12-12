# Installation (Windows)

## Requirements

- Windows 10 or 11, signed in as a normal user (no administrator rights needed)
- 16 GB RAM; an NVIDIA GPU with 6 GB runs `qwen3:4b` fully on the GPU (tested: RTX 3050 Laptop)
- About 6 GB free disk space (model 2.5 GB, Python environment, data)
- Internet access for installation and research

## Steps

1. Install the tools.

   ```powershell
   winget install --id astral-sh.uv -e
   ```

   ```powershell
   winget install --id Git.Git -e
   ```

   ```powershell
   winget install --id Ollama.Ollama -e
   ```

   Open a **new** PowerShell window afterwards so that `uv`, `git` and `ollama` are found. Do this in a normal PowerShell window: software installed from inside another app may not be visible to Task Scheduler.

2. Download the model (2.5 GB).

   ```powershell
   ollama pull qwen3:4b
   ```

3. Get the code and install the exact pinned packages. uv downloads Python 3.13 if needed.

   ```powershell
   git clone https://github.com/Bhanuprakash4545/lokesh-growth-os.git
   ```

   ```powershell
   cd lokesh-growth-os
   ```

   ```powershell
   uv sync --locked
   ```

4. Create the database (`data\lgo.db`) with all migrations.

   ```powershell
   uv run lgo init-db
   ```

5. Start the dashboard and open http://127.0.0.1:8765/. Stop it with Ctrl+C.

   ```powershell
   uv run lgo serve
   ```

   **Operations** should show "Ollama running" with `qwen3:4b`.

6. Optional: adjust `config\automation.yaml` (limits and the stop switch), `config\sources.yaml` (research sources) and `config\creative.yaml` (your visual direction; the default is neutral). Restart the dashboard afterwards.

7. Register the scheduled task (runs only while you are signed in).

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\windows\install-lgo-task.ps1
   ```

   Then open **Operations**, tick **Run automatically**, set the time (IST) and days, and save. Nothing runs automatically until you do.

8. Check it.

   ```powershell
   Get-ScheduledTask -TaskName "LokeshGrowthOS-Tick" | Get-ScheduledTaskInfo
   ```

## Where things are

| What | Where |
|---|---|
| Database and uploads | `data\` (never committed) |
| Backups | `..\lgo-backups\` (next to the repository) |
| Scheduled-run log | `..\lgo-logs\tick.log` |

## Upgrading

Disable the schedule first, then:

```powershell
git pull
```

```powershell
uv sync --locked
```

```powershell
uv run lgo init-db
```

The scheduled task never installs or upgrades packages itself, so `uv sync` is required after an update. Run the installer script again if `scripts\windows` changed.

## Removing

```powershell
Unregister-ScheduledTask -TaskName "LokeshGrowthOS-Tick" -Confirm:$false
```

Then delete the repository, `lgo-backups` and `lgo-logs` folders.
