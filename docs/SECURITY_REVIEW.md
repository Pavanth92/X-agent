# Security Review

Date: 2026-12-01. Scope: both reference packages (read-only) and the security design of Lokesh Growth OS.
No secret values were copied into this document or any other output.

## 0. Immediate actions for vi (do these first)

1. **Stop sharing `browser_profile/`.** Remove it from the project's shared folder and from wherever it was received from. Do not open it in a browser.
2. **Treat the X session in that profile as exposed.** Whoever owns the account that logged in with it (most likely the original author's account; possibly yours if you ran the agents) should, on X: log out of all other sessions, change the password, review connected apps, and change the X Chat passcode.
3. **If you ran any of these agents on your own account:** stop them now, then rotate every key you put in their `.env` (Groq, Gemini, Cerebras, OpenRouter, Pexels, Hugging Face) and revoke any Gmail App Password created for `x_mailer`.
4. **Check whether agent17 is still running somewhere you control.** `agent17_history.json` has entries from about 30 minutes before this review began (2026-12-01 13:11, local time).
5. Do not install or run the reference project's `requirements.txt` or missing helper modules if they are offered later without an audit.

---

## 1. browser_profile findings

Inspection method: directory listing of the copy in the project folder, SQLite schema and row counts (no row contents) for two small databases, and hostname/path counts from one cache file (`Cache_Data/data_1`), copied locally first. The full cache was not scanned, per instructions.

| Observation | Detail |
|---|---|
| Type | Chromium user-data directory (Playwright persistent context), ~207 MB, 994 files in the copy |
| Completeness | `Default/` contains only entries that sort alphabetically up to `Cache` (Account Web Data, Affiliation Database, AutofillAiModelCache, AutofillStrikeDatabase, BookmarkMergedSurfaceOrdering, BudgetDatabase, Cache). **`Network/Cookies`, `Login Data`, `Local Storage`, `Session Storage`, `Preferences` and the top-level `Local State` are not present in this copy.** The copy looks truncated (an interrupted upload or partial sync) |
| Evidence of a logged-in X session | The cache index lists `https://x.com/home` 119 times and Cloudflare challenge pages 172 times; profile pages of the agent17 quote targets are cached. The home timeline is only served to logged-in users |
| Account Web Data, Affiliation Database | Only metadata/public-suffix rows. No saved passwords or autofill entries |
| Cache contents | Cached x.com responses and media (`pbs.twimg.com`, `video.twimg.com`). Cached pages can contain account-specific timeline data. A targeted check found no `auth_token`, `Authorization` or `Set-Cookie` strings in `data_1`; two `ct0`/`kdt` matches were false positives inside video segment URLs |

**Assessment.** The copy in this project does not appear to contain the cookie database, so the live session token is probably not in *this* copy. The original folder it was taken from is a complete profile: per HOW_TO_USE.pdf ("Your session is saved in a browser_profile folder and every agent reuses it"), it holds the X session cookies. On Windows those cookies are encrypted with DPAPI and readable by the same Windows user or by malware running as that user. A full copy moved elsewhere is still sensitive. Sharing a complete profile is equivalent to sharing a logged-in X session.

**Recommendation.** Rotate as in §0, delete the profile from shared locations, and never transfer browser profiles between people. The new system has no browser profile at all.

---

## 2. Findings in the reference code

| ID | Severity | Finding | Location | Notes |
|---|---|---|---|---|
| S1 | Critical | Session cookies exported to plaintext `x_session_cookies.json` and injected into three other profiles | agent29 L983–1013; agent28 L1090–1099; agent30 L30, L94; agent31 L111 | Any process or person who can read the folder can take over the X session |
| S2 | Critical | Shared Chromium profile with a logged-in X session | `browser_profile/` | See §1 |
| S3 | High | X Chat passcode stored as `X_CHAT_PASSCODE` in plaintext `.env` and typed into the page by automation | agent30 `_env`, `enter_passcode` | The passcode protects encrypted DMs; storing it next to the session cookies defeats it |
| S4 | High | Indirect prompt injection into process control: the dashboard LLM's context includes the live feed (text from X), and any `ACTION restart/posts/penalty` line in its output is executed | agent33 `chat()` | A post or display name containing "ACTION posts 900" could change posting volume or restart agents |
| S5 | High | Alert e-mail recipient defaults to a hard-coded personal address of a third party when `ALERT_EMAIL_TO` is not set | x_mailer `DEFAULT_TO` | Anyone running the package without that variable sends their account status, limits and logs to that person |
| S6 | Medium | Persistent OS power-policy change: lid close "do nothing" on AC **and battery** | agents 7, 17, 28, 29 (`powercfg`) | Laptop keeps running in a bag: overheating and battery risk. Not reverted on exit |
| S7 | Medium | Recursive deletion of Chromium `SingletonLock`/`SingletonCookie` | agent17 `_kill_stale_browser_locks` | Can corrupt a profile in use by another process |
| S8 | Medium | `taskkill /F` by PIDs from a cached scan | agent32, agent33 | PID reuse can kill unrelated processes |
| S9 | Medium | Dashboard: no Host-header check, so a DNS-rebinding page can read `/api/status`; POSTs without an `Origin` header are accepted | agent33 `do_GET`/`do_POST` | Bound to 127.0.0.1, which limits exposure |
| S10 | Medium | Control dashboard loads scripts from cdnjs and jsDelivr without Subresource Integrity | agent33_dashboard.html L426–427 | A CDN compromise runs code in a page that can restart processes |
| S11 | Medium | Third-party image endpoint called with a spoofed `Referer` and generic User-Agent; prompts sent to it | agent22 `_pollinations` | Terms and data handling unknown |
| S12 | Low | `sys.path.insert(0, script_dir)` and `os.chdir` in every agent; imports of unaudited sibling modules | all | Any file dropped into the folder with a module's name is executed |
| S13 | Low | `.env` parsed by hand in three places, with no permission checks | x_mailer, agent30 | |
| S14 | Low | Personal paths and identities hard-coded (Windows user path in launchers, handle in four files) | launchers, B | Privacy and portability |
| S15 | Info | 187 broad `except Exception` handlers, mostly silent | all | Security-relevant failures (login, limits) go unnoticed |

### 2.1 Account and policy risk (not a code vulnerability, but the largest risk)
X's Automation rules state that non-API automation such as scripting the website "may result in the permanent suspension of your account", and prohibit automated likes, bulk/indiscriminate following and unfollowing, unsolicited automated replies and bulk or unsolicited DMs. OCR terms exclude content "created or posted using automated means" and prohibit bots that "artificially generate likes, follows, views, comments, or shares". The reference system does all of these. Running it on `your_handle` would put the account at risk.

---

## 3. Security design for Lokesh Growth OS

### 3.1 Threat model

| Asset | Threat | Control |
|---|---|---|
| X account | Suspension, takeover | System holds **no** X credentials, cookies or tokens; no X write capability; human posts manually |
| LLM API keys | Theft, runaway spend | OS keyring; per-provider day/month budgets enforced before each call; keys never logged; ledger alerts at 50/80/100% |
| Local DB (drafts, analytics) | Disclosure | File in user profile directory; OS permissions; optional SQLCipher if vi wants encryption at rest; nightly backup to a local folder vi chooses |
| Dashboard | CSRF, DNS rebinding, XSS | Bind 127.0.0.1; reject requests whose `Host` is not `127.0.0.1:<port>`/`localhost:<port>`; CSRF token on all POSTs; strict CSP with no third-party scripts (HTMX vendored); auto-escaping templates |
| Agent pipeline | Prompt injection from imported/competitor/web text | Untrusted text wrapped and labelled in prompts; agents have **no tools** that change config, budgets, jobs or files; LLM output is data that is only ever stored and shown, never executed or parsed into commands |
| Outbound network | Exfiltration, SSRF | `ctx.fetch` allows GET only to hosts in `sources`, blocks private IP ranges, caps size and time; provider hosts fixed in config |
| Supply chain | Malicious dependency | `uv.lock` with hashes; minimal dependency set; no browser-automation packages (CI check) |
| Privacy | Personal data sent to cloud LLMs | `privacy: local_only` for analytics and personal notes; cloud only for drafting/judging content that will be public anyway |

### 3.2 Secure defaults checklist (build-time acceptance)
- [ ] No `playwright`, `selenium`, `undetected-chromedriver` or similar in the lockfile (CI fails if added).
- [ ] No code path that sends a request to `x.com`/`api.x.com`/`twitter.com` other than opening the compose intent in vi's own browser.
- [ ] Secrets only via keyring; startup refuses a world-readable `.env`.
- [ ] Budgets configured before any cloud provider is enabled; default budget 0.
- [ ] Dashboard binds 127.0.0.1 only; Host check and CSRF tests pass.
- [ ] Ledger records 100% of LLM calls (test with a fake adapter).
- [ ] Logs redact keys and long prompt bodies by default.
- [ ] Backups and `data/` excluded from git and from any shared folder.
