# Legacy X agents (reference only)

These are the older browser-automation bots that Lokesh Growth OS replaced. They drive a logged-in Chrome window with Playwright to post, reply, like, follow, unfollow and DM at high volume.

**Read this before running anything here.** X's rules forbid automated likes, follows, bulk replies and DMs through the website. Accounts that do this get rate-limited, shadow-banned or suspended. The audit in [../docs/FORENSIC_AUDIT.md](../docs/FORENSIC_AUDIT.md) explains what these scripts did and why the project moved away from them. They are here so you can study the ideas (prompts, language detection, scheduling, budgets), not as a recommended way to grow an account.

## What's here

- `v1/`: the first set of agents (agent7, agent17, agent18, agent22) and `HOW_TO_USE.pdf`. Some shared helper files the PDF mentions (`config.py`, `browser_utils.py`, `llm_router.py`, ...) were never in this copy, so these scripts won't run as-is.

## What was removed before publishing

- The Chrome browser profile (`browser_profile/`). It held a logged-in X session with cookies.
- `agent17_history.json`, the posting history of the account these bots ran on.
- Account handles, now `your_handle`.

If you run them anyway, put your keys in `.env` (see `../.env.example`) and never commit `browser_profile/` or `x_session_cookies.json`.
