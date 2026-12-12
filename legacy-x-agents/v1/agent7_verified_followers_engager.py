"""
agent7_verified_followers_engager.py

Agent 7 — Verified Followers Engagement Agent
Reply posting is disabled by default through config.ENABLE_REPLIES.

This agent:
1. Navigates to your authenticated account's followers page (/verified_followers & /followers).
2. Extracts verified followers (accounts with verified badges).
3. Visits each verified follower's profile.
4. Finds their latest recent tweet within 48 hours.
5. Generates a contextual reply and appends a friendly CTA asking them to react to your posts if visible in their feed.
6. Posts the reply and records the action in state_store so followers are not repeatedly spammed.

Usage:
    python agent7_verified_followers_engager.py              # Live mode
    python agent7_verified_followers_engager.py --dry-run    # Dry-run simulation mode
    python agent7_verified_followers_engager.py --limit=50    # Custom limit of followers per run
"""

import argparse
import datetime
import os
import random
import re
import sys
import time

from dotenv import load_dotenv

import config
import state_store
from browser_utils import (
    Browser,
    human_pause,
    human_scroll,
    human_type,
    safe_click,
    wait_for_compose_box,
    wait_for_submit_button,
)
from groq_client import generate_reply
from login_check import ensure_logged_in

load_dotenv()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def enable_windows_keepalive():
    """
    Prevents Windows from sleeping when laptop lid is closed or machine is idle.
    1. Sets thread execution state in kernel32 (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
    2. Invokes powercfg to set lid-close action to 'Do Nothing' (AC + Battery)
    """
    if sys.platform != "win32":
        return

    import ctypes
    import subprocess

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_DISPLAY_REQUIRED = 0x00000002
    ES_AWAYMODE_REQUIRED = 0x00000040

    try:
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED | ES_DISPLAY_REQUIRED
        )
        print("[agent7] 🛡️ Windows Sleep Guard ACTIVE (Lid-close & idle sleep prevented)")
    except Exception as exc:
        print(f"[agent7] Warning setting thread execution state: {exc}")

    try:
        # On AC (charger connected)
        subprocess.run(
            [
                "powercfg", "/SETACVALUEINDEX", "SCHEME_CURRENT",
                "4f971e89-eebd-4455-a8de-9e59040e7347",
                "5ca83367-6e45-459f-a27b-476b1d01c936", "000"
            ],
            capture_output=True, check=False
        )
        # On Battery (DC)
        subprocess.run(
            [
                "powercfg", "/SETDCVALUEINDEX", "SCHEME_CURRENT",
                "4f971e89-eebd-4455-a8de-9e59040e7347",
                "5ca83367-6e45-459f-a27b-476b1d01c936", "000"
            ],
            capture_output=True, check=False
        )
        subprocess.run(["powercfg", "/SETACTIVE", "SCHEME_CURRENT"], capture_output=True, check=False)
        print("[agent7] 🛡️ Lid-close policy set to 'Do Nothing' (AC + Battery)")
    except Exception:
        pass


def safe_str(s: str) -> str:
    """Safely sanitize text for printing on Windows console."""
    if not s:
        return ""
    return s.encode("ascii", errors="ignore").decode("ascii")


OWN_HANDLE = os.getenv("TWITTER_HANDLE", "").lstrip("@")

_CTA_VARIATIONS = [
    "",
]


# ─────────────────────────────────────────────────────────────────────────────
# DOM HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _is_verified_cell(cell) -> bool:
    """Return True if a follower cell on the followers page has a verified badge."""
    try:
        if cell.locator("[data-testid='icon-verified']").count() > 0:
            return True
        if cell.locator("svg[data-testid='icon-verified']").count() > 0:
            return True
        if cell.locator("[data-testid='user-verified-badge']").count() > 0:
            return True
        if cell.locator("svg[aria-label*='Verified']").count() > 0:
            return True
        if cell.locator("[aria-label*='Verified account']").count() > 0:
            return True
    except Exception:
        pass
    return False


def _extract_verified_followers_batch(page, batch_size: int = 50, scanned_cells: set = None, is_verified_tab: bool = False) -> list[str]:
    """
    Scroll the followers page and extract up to batch_size new verified follower handles.
    """
    if scanned_cells is None:
        scanned_cells = set()

    batch = []
    scroll_attempts = 0

    # Wait for initial cell load
    try:
        page.wait_for_selector("[data-testid='UserCell']", timeout=10000)
    except Exception:
        print("[agent7] Timed out waiting for UserCell on followers page.")
        return batch

    while len(batch) < batch_size and scroll_attempts < 15:
        try:
            cells = page.locator("[data-testid='UserCell']").all()
        except Exception:
            cells = []

        new_found_in_pass = 0
        for cell in cells:
            if len(batch) >= batch_size:
                break
            try:
                link = cell.locator("a[href^='/']").first
                if not link or link.count() == 0:
                    continue

                href = (link.get_attribute("href", timeout=1000) or "").strip("/")
                if not href or "/" in href or href.lower() in ("home", "explore", "notifications", "messages", "settings"):
                    continue

                handle = href.lower()
                if handle in scanned_cells:
                    continue
                scanned_cells.add(handle)
                new_found_in_pass += 1

                if OWN_HANDLE and handle == OWN_HANDLE.lower():
                    continue

                # On /verified_followers tab, all cells are verified followers
                is_verified = is_verified_tab or _is_verified_cell(cell)
                if is_verified:
                    batch.append(handle)
                    print(f"[agent7] Found verified follower: @{handle} ({len(batch)}/{batch_size})")
            except Exception:
                continue

        if len(batch) < batch_size:
            try:
                human_scroll(page, times=1)
                time.sleep(1.5)
            except Exception:
                break
            scroll_attempts += 1
            if new_found_in_pass == 0 and scroll_attempts > 4:
                break

    return batch


def _get_latest_tweets(page, handle: str, max_posts: int = 5) -> list[dict]:
    """
    Visit @handle profile and extract up to max_posts recent tweets within 72h.
    """
    url = f"https://x.com/{handle}"
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=25000)
        time.sleep(random.uniform(3.0, 5.0))
    except Exception as exc:
        print(f"[agent7] Navigation failed for @{handle}: {exc}")
        return []

    try:
        page.wait_for_selector("article[data-testid='tweet']", timeout=8000)
    except Exception:
        print(f"[agent7] No tweets rendered for @{handle}")
        return []

    # Scroll slightly to load up to 10-12 tweets
    try:
        human_scroll(page, times=2)
        time.sleep(1.5)
    except Exception:
        pass

    try:
        tweets = page.locator("article[data-testid='tweet']").all()
    except Exception:
        return []

    results = []
    for tweet in tweets:
        if len(results) >= max_posts:
            break
        try:
            link_el = tweet.locator("a[href*='/status/']").first
            if not link_el or link_el.count() == 0:
                continue
            href = link_el.get_attribute("href", timeout=1500)
            if not href:
                continue
            m = re.search(r"/status/(\d+)", href)
            tid = m.group(1) if m else ""
            if not tid:
                continue

            dt_str = None
            try:
                time_el = tweet.locator("time").first
                if time_el and time_el.count() > 0:
                    dt_str = time_el.get_attribute("datetime", timeout=1500)
            except Exception:
                pass

            if dt_str:
                try:
                    posted = datetime.datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
                    now = datetime.datetime.now(datetime.timezone.utc)
                    age_h = (now - posted).total_seconds() / 3600
                    if age_h > 72:
                        continue
                except Exception:
                    pass

            text = ""
            try:
                text_el = tweet.locator("[data-testid='tweetText']").first
                if text_el and text_el.count() > 0:
                    text = (text_el.inner_text(timeout=1500) or "").strip()
            except Exception:
                pass

            if not text:
                continue

            results.append({"tweet_id": tid, "text": text, "element": tweet})
        except Exception:
            continue

    return results


def _post_reply(page, tweet_el, tid: str, reply_text: str, dry_run: bool) -> bool:
    """Click reply, type reply + CTA, submit."""
    if not config.ENABLE_REPLIES:
        print("[agent7] Reply posting is disabled.")
        return False
    if dry_run:
        print(f"[agent7] [DRY-RUN] Would reply to tweet {tid}:\n{reply_text}")
        return True

    try:
        reply_btn = tweet_el.locator("[data-testid='reply']").first
        if not reply_btn or reply_btn.count() == 0 or not reply_btn.is_visible():
            print(f"[agent7] Reply button not visible for tweet {tid}")
            return False

        reply_btn.scroll_into_view_if_needed()
        safe_click(reply_btn, page, timeout_ms=8000)
        time.sleep(1.5)

        box = wait_for_compose_box(page, timeout_ms=10000)
        if not box:
            print("[agent7] Reply box did not open")
            return False

        human_pause(1.0, 2.5)

        try:
            box.fill(reply_text)
        except Exception:
            human_type(box, reply_text)

        time.sleep(1.5)

        submit = wait_for_submit_button(page, is_reply=True, timeout_ms=8000)
        if not submit or not submit.is_visible() or not submit.is_enabled():
            print("[agent7] Submit button not enabled")
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return False

        safe_click(submit, page, timeout_ms=8000)
        print(f"[agent7] Replied to tweet {tid} successfully.")
        time.sleep(random.uniform(3.0, 5.0))
        return True
    except Exception as exc:
        print(f"[agent7] Reply failed for tweet {tid}: {exc}")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False


# ─────────────────────────────────────────────────────────────────────────────
# MAIN SESSION (BATCHED BY 50)
# ─────────────────────────────────────────────────────────────────────────────

def run_verified_followers_session(limit: int = 999999, batch_size: int = 50, dry_run: bool = False, continuous: bool = True) -> int:
    """
    Run session of verified follower engagement in strict batches of 50.
    Includes automatic keepalive, sleep prevention, and resilient auto-reconnect
    if the laptop lid is closed or the browser pipe disconnects.
    """
    if not config.ENABLE_REPLIES:
        print("[agent7] Reply-only agent is disabled; no actions taken.")
        return 0

    enable_windows_keepalive()

    print(f"\n============================================================")
    print(f" AGENT 7 — VERIFIED FOLLOWERS ENGAGER (KEEPALIVE MODE)")
    print(f" Batch Size : {batch_size}  |  Limit: {limit}")
    print(f" Continuous : {continuous} (24/7 background run with lid closed)")
    print(f"============================================================\n")

    total_engaged = 0
    scanned_cells = set()
    consecutive_errors = 0

    while total_engaged < limit:
        # Re-assert sleep prevention on each session attempt
        enable_windows_keepalive()

        try:
            with Browser() as browser:
                page = browser.page

                # Step 1: Navigate home & login check
                print("[agent7] Checking login status...")
                try:
                    page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=25000)
                    time.sleep(2.0)
                except Exception as exc:
                    print(f"[agent7] Error opening x.com/home: {exc}")
                    time.sleep(10)
                    continue

                if not ensure_logged_in(page):
                    print("[agent7] Login check failed — please check login status")
                    time.sleep(30)
                    continue

                # Step 2: Extract own handle if not set
                own_handle = OWN_HANDLE
                if not own_handle:
                    try:
                        link = page.locator("a[data-testid='AppTabBar_Profile_Link']").first
                        href = link.get_attribute("href") if link.count() else ""
                        own_handle = href.strip("/")
                    except Exception:
                        pass

                if not own_handle:
                    print("[agent7] Could not detect Twitter handle. Set TWITTER_HANDLE in .env")
                    return 0

                print(f"[agent7] Logged in as @{own_handle}")

                # Inner loop for batches within this browser session
                while total_engaged < limit:
                    followers_url = f"https://x.com/{own_handle}/verified_followers"
                    print(f"\n[agent7] Scanning batch of {batch_size} verified followers at {followers_url}...")
                    try:
                        page.goto(followers_url, wait_until="domcontentloaded", timeout=25000)
                        time.sleep(2.0)
                    except Exception as exc:
                        print(f"[agent7] Navigation error to verified followers: {exc}")
                        break

                    batch = _extract_verified_followers_batch(page, batch_size=batch_size, scanned_cells=scanned_cells, is_verified_tab=True)

                    if not batch:
                        followers_url = f"https://x.com/{own_handle}/followers"
                        print(f"[agent7] Checking standard followers list: {followers_url}")
                        try:
                            page.goto(followers_url, wait_until="domcontentloaded", timeout=25000)
                            time.sleep(2.0)
                        except Exception as exc:
                            print(f"[agent7] Navigation error to followers: {exc}")
                            break
                        batch = _extract_verified_followers_batch(page, batch_size=batch_size, scanned_cells=scanned_cells, is_verified_tab=False)

                    if not batch:
                        print("[agent7] No more new verified followers found in this pass.")
                        if continuous:
                            print("[agent7] Resting 5 minutes before checking for new verified followers...")
                            time.sleep(300)
                            scanned_cells.clear()  # reset cache so next cycle re-scans for new followers
                            continue
                        else:
                            break

                    print(f"\n[agent7] Batch of {len(batch)} verified followers collected. Starting reply pass...")

                    batch_engaged = 0
                    for handle in batch:
                        if total_engaged >= limit:
                            break

                        if state_store.seen("agent7_engaged_followers", handle):
                            print(f"[agent7] Already engaged with @{handle} recently — skipping.")
                            continue

                        print(f"\n[agent7] Processing verified follower @{handle} ({total_engaged + 1}/{limit})...")
                        tweets_list = _get_latest_tweets(page, handle, max_posts=6)

                        if not tweets_list:
                            print(f"[agent7] No recent posts found for @{handle} within 72h — skipping.")
                            continue

                        print(f"[agent7] Found {len(tweets_list)} recent posts for @{handle}. Engaging across posts...")
                        engaged_on_follower = 0
                        for tweet_data in tweets_list:
                            tid = tweet_data["tweet_id"]
                            if state_store.seen("replied_tweet_ids", tid):
                                print(f"[agent7] Already replied to tweet {tid} — skipping.")
                                continue

                            snippet = safe_str(tweet_data['text'][:60])
                            print(f"[agent7] Post ({tid}): \"{snippet}...\"")

                            # Like the post
                            try:
                                like_btn = tweet_data["element"].locator("button[data-testid='like']").first
                                if like_btn and like_btn.count() > 0 and like_btn.is_visible():
                                    safe_click(like_btn, page)
                                    time.sleep(1.0)
                                    print(f"[agent7] Liked post {tid}")
                            except Exception:
                                pass

                            # Reply to the post
                            print(f"[agent7] Generating reply via Groq AI...")
                            raw_reply = generate_reply(tweet_data["text"])
                            if not raw_reply:
                                continue

                            full_reply = raw_reply.strip()
                            print(f"[agent7] Submitting reply to @{handle} on post {tid}...")
                            success = _post_reply(page, tweet_data["element"], tid, full_reply, dry_run=dry_run)

                            if success:
                                engaged_on_follower += 1
                                total_engaged += 1
                                state_store.mark("replied_tweet_ids", tid)
                                print(f"[agent7] Successfully replied to post {tid} of @{handle} (Total engaged: {total_engaged})")

                            time.sleep(random.uniform(3.0, 6.0))

                        if engaged_on_follower > 0:
                            batch_engaged += 1
                            state_store.mark("agent7_engaged_followers", handle)
                            print(f"[agent7] Finished multi-post engagement for @{handle} ({engaged_on_follower} posts engaged).")

                        # Human pause between verified follower handles
                        time.sleep(random.uniform(5.0, 9.0))

                    print(f"\n[agent7] Batch complete: Engaged with {batch_engaged} verified followers in this batch.")
                    consecutive_errors = 0

                    if not continuous and total_engaged >= limit:
                        break

        except Exception as exc:
            consecutive_errors += 1
            print(f"\n[agent7] Browser pipe blip/error ({exc}).")
            print(f"[agent7] (Lid-close recovery active) Reopening browser in 15 seconds (error #{consecutive_errors})...\n")
            time.sleep(15)
            continue

    print(f"\n[agent7] Session complete: Total {total_engaged} verified followers engaged.")
    return total_engaged


# ─────────────────────────────────────────────────────────────────────────────
# CLI ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="agent7",
        description="Agent 7 — Verified Followers Engager (Lid-Close Protected)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulate actions without posting")
    parser.add_argument("--limit", type=int, default=999999, help="Number of verified followers to engage")
    parser.add_argument("--once", action="store_true", help="Run once without continuous 24/7 looping")
    args = parser.parse_args()

    run_verified_followers_session(limit=args.limit, dry_run=args.dry_run, continuous=(not args.once))


if __name__ == "__main__":
    main()
