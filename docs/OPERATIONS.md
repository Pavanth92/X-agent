# Operating guide

## A normal day

1. The scheduled run researches, drafts, checks and fills the **Review** queue, then frees the GPU.
2. Open the dashboard (`uv run lgo serve`) and look at **Operations** for problems.
3. In **Review**, open **Inspect the full package**: post or thread, sources, evidence level, claims, briefs. Approve, edit or reject. A short rejection reason teaches the optimiser.
4. If the package has a visual, follow "Creative assets" below.
5. When it is **ready**, post it yourself on X, then paste the link in **Calendar**.
6. After a day or more, enter the numbers in **Performance**.

## Scheduled runs

Task Scheduler runs `lgo tick` at sign-in and every 30 minutes. A tick does nothing unless today's run is due. The run happens once per day at the time and days set in **Operations**; if the laptop was off, it happens at the first tick later that day. Earlier missed days are not replayed. Details: [DAILY_OPERATIONS.md](DAILY_OPERATIONS.md).

Scheduled ticks, **Run now**, **Run next job** and `lgo worker` all use the same stop switch, run lock, pipeline and model unload. Only one can run at a time.

**Stop everything:** Operations, *Stop all automation* (or `automation_enabled: false` in `config/automation.yaml`). A run in progress stops before its next topic; a model call already running finishes. An unreadable file counts as stopped.

## Creative assets

1. Open the package (or **Creative Studio**) and read the brief. Everything in it was checked against the source.
2. **Copy prompt**, paste it into the Gemini app or another tool you are authorised to use, and download the result. No image API is connected.
3. **Upload** it (PNG, JPEG, GIF, WebP up to 10 MB; MP4 up to 50 MB). Each upload is a new version.
4. Look at it, answer the eight questions and type every word you can read on it. Numbers you type are checked against the source.
5. **Approve** or **Reject**. The package becomes ready when every visual is approved. *Post without this visual* drops it.

Text in generated images is never read automatically. Location data is flagged but not removed: re-export the file.

## What the optimiser learns from

| Kind | Data | Status needed before any claim |
|---|---|---|
| Editorial | Your approvals, rejections and reasons | 5 new decisions to change anything; 20 per version to compare versions |
| Audience | Replies, reposts, bookmarks, profile visits, follows per impression (at least 3 entered, at least 200 impressions) | 12 measured posts in each group or version, 95% probability |
| Commercial | Link clicks, conversions, revenue | 8 posts before it counts at all; 12 per group to compare |

Likes and raw impressions are never scored. Until posts are published and measured, learning is limited to editorial feedback, and nothing shows that the optimiser improves audience growth. Every change is a version you can roll back in **Optimisation**.

## Troubleshooting

| Problem | Do this |
|---|---|
| "Ollama is not running" | Start Ollama from the Start menu, then **Retry** in Operations |
| "Model is not installed" | `ollama pull qwen3:4b` |
| Ticks do not appear | Check the task (INSTALLATION step 8) and `..\lgo-logs\tick.log`; you must be signed in |
| Task result 1 | A job failed; Operations shows the error and the fix |
| "Another run is in progress" | Wait. A crashed run frees its lock within 45 minutes |
| A source shows *failed* or *waiting* | Others continue; it is retried with growing waits, at most 20 hours |
| arXiv shows no items | Its feed is empty at weekends |
| A package has no visual or brief | The source did not support it; the post is kept without a visual |
| `uv` is not recognised | Open a new PowerShell window, or use the full path printed by `winget` |
| Page shows 403 | Reload the page and try again (expired form) |
| Something is badly wrong | [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md) |

## Housekeeping

`tick.log` rotates at about 2 MB and keeps five old files. The 20 newest automatic backups are kept; manual ones are yours to delete. Uploads are never deleted, including replaced versions, so `data\assets` grows with use.
