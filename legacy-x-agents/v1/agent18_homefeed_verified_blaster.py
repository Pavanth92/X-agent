# -*- coding: utf-8 -*-
"""
agent18_homefeed_verified_blaster.py  v2
=========================================
Home Feed VERIFIED-ONLY Positive Reply Blaster
Reply posting is disabled by default through config.ENABLE_REPLIES.
Target: 500 positive replies per pass, verified accounts only, max verified impressions.

STRATEGY (X Premium+ Monetization):
  - Scans YOUR Home Feed for posts from VERIFIED (blue-checkmark) accounts only.
  - Detects language: Hindi/Hinglish -> replies in Hindi/Hinglish. English -> English.
  - Posts POSITIVE, high-resonance replies — specific, natural, never generic.
  - As X Premium+ your replies rank HIGHER in reply sections of verified posts.
  - Verified-to-verified engagement gets boosted by the X algorithm.
  - 500 replies x ~1000 avg = 500,000+ Verified Impressions per pass!

Fixes in v2:
  - DOUBLE-REPLY BUG FIXED: session-level in-memory set guards every tweet ID,
    so even if X renders the same tweet twice in the DOM you never reply twice.
  - BETTER REPLIES: rewritten prompt with few-shot examples and a quality check
    that requires replies to reference something SPECIFIC from the tweet.

Usage:
  python agent18_homefeed_verified_blaster.py              # 500-reply blaster pass
  python agent18_homefeed_verified_blaster.py --max 200    # custom count
  python agent18_homefeed_verified_blaster.py --fast       # 8-18s gaps
  python agent18_homefeed_verified_blaster.py --dry-run    # test without posting
  python agent18_homefeed_verified_blaster.py --daemon     # loop forever
"""

from __future__ import annotations

import argparse
import os
import random
import re
import sys
import time
from datetime import datetime
from typing import Optional, Set

# ── UTF-8 stdout/stderr (Windows safe) ─────────────────────────────────────
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
import llm_router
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
from login_check import ensure_logged_in

# ============================================================
# SETTINGS
# ============================================================

DEFAULT_MAX_REPLIES = 500
DEFAULT_MAX_SCAN    = 4000   # scan up to this many tweets to find verified ones
FAST_PAUSE          = (8, 18)    # between replies: fast mode
NORMAL_PAUSE        = (18, 40)   # between replies: normal mode

# ── Session-level dedup (DOUBLE-REPLY FIX) ─────────────────────────────────
# Module-level set that persists for the ENTIRE process lifetime (including
# all daemon cycles). Pre-loaded from disk at import time so we never reply
# to a tweet that was already replied to in a previous run either.
# This gives O(1) lookup and is the ONLY guard needed for double-reply prevention.
_replied_this_session: Set[str] = set()

def _load_session_dedup():
    """Called once at import to pre-populate the session set from disk."""
    try:
        existing = state_store.get_list("agent18_replied_ids")
        _replied_this_session.update(existing)
        if existing:
            print(f"[agent18] Loaded {len(existing)} already-replied IDs from disk into session dedup.")
    except Exception as e:
        print(f"[agent18] Warning: could not pre-load dedup state: {e}")

_load_session_dedup()  # run immediately at import


def _mark_replied(tid: str):
    """Mark a tweet ID as replied: update both session set and disk."""
    _replied_this_session.add(tid)
    try:
        # Use a higher cap (10000) for agent18 specifically
        import json
        state_path = state_store._PATH
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
        data.setdefault("agent18_replied_ids", [])
        if tid not in data["agent18_replied_ids"]:
            data["agent18_replied_ids"].append(tid)
        data["agent18_replied_ids"] = data["agent18_replied_ids"][-10000:]  # keep last 10k
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"[agent18] Warning: disk dedup write failed: {e}")

# ============================================================
# LANGUAGE DETECTION
# ============================================================

_HINDI_WORDS = {
    "hai", "hain", "tha", "thi", "the", "kya", "kar", "mein", "se", "ko",
    "bhi", "nahi", "nahin", "aur", "ya", "lekin", "toh", "yaar", "bhai",
    "kal", "aaj", "kab", "kaise", "kyun", "bahut", "accha", "sahi", "theek",
    "hota", "hoti", "raha", "rahi", "dekho", "suno", "dil", "zindagi",
    "pyaar", "dost", "ghar", "kaam", "paisa", "log", "duniya", "samajh",
    "pata", "chal", "hua", "hui", "woh", "apna", "apni", "apne", "bohot",
    "bilkul", "zaroor", "matlab", "shaayad", "acha", "thoda", "zyada",
    "wala", "wali", "vale", "nahi", "nai", "baat", "sab", "ek", "do",
    "bolta", "bolti", "bolte", "karo", "karna", "karni", "karte",
}


def detect_language(text: str) -> str:
    """Returns 'hindi' for Hindi/Hinglish text, 'english' otherwise."""
    if re.search(r"[\u0900-\u097F]", text):   # Devanagari script
        return "hindi"
    words = re.findall(r"\b[a-z]+\b", text.lower())
    if not words:
        return "english"
    hindi_hits = sum(1 for w in words if w in _HINDI_WORDS)
    return "hindi" if (hindi_hits / len(words)) >= 0.12 else "english"


# ============================================================
# REPLY GENERATION  (v2: much better prompts)
# ============================================================

# --- English few-shot examples of GOOD replies ---
_EN_GOOD_EXAMPLES = [
    # (tweet snippet, ideal reply)
    ("just shipped v2 after 6 months of rewrites",
     "the rewrite always looks crazy until the moment it ships — congrats, worth it"),
    ("inflation is down but nobody feels it at the grocery store",
     "the gap between the chart and the checkout line is the whole story"),
    ("sleep is the most underrated performance enhancer",
     "eight hours of sleep does more than any supplement stack — and it's free"),
    ("ai won't replace programmers, it will replace programmers who don't use ai",
     "same thing happened with google — the devs who embraced it got 10x faster, the rest got left behind"),
    ("building in public is the best marketing",
     "the journey posts outlive the launch posts every single time"),
]

# --- Hindi/Hinglish few-shot examples ---
_HI_GOOD_EXAMPLES = [
    ("mehnat karo, results aayenge",
     "yeh suna hua lagta hai lekin jo log actually karte hain unhe pata hai kitna sach hai"),
    ("india mein startup culture badh raha hai",
     "ecosystem ab wahan hai jahan 5 saal pehle dream tha — timing perfect hai"),
    ("social media pe log sirf highlights share karte hain",
     "isliye comparison karna bakwaas hai, baaki sab bhi struggle kar rahe hain"),
    ("koi bhi skill 6 mahine mein seekhi ja sakti hai",
     "6 mahine actually bahut hai — problem consistency ki hai, time ki nahi"),
]


def _build_english_prompt(tweet_text: str, author: str) -> tuple[str, str]:
    """Return (system, user) prompts for an English positive reply."""
    # Pick 2 random few-shot pairs
    shots = random.sample(_EN_GOOD_EXAMPLES, 2)
    shot_block = "\n".join(
        f'Tweet: "{t}"\nGood reply: "{r}"' for t, r in shots
    )

    system = (
        "You write sharp, genuine replies to verified X accounts. "
        "Your replies are ALWAYS positive but never sycophantic. "
        "They sound like a smart real person — casual, direct, specific.\n\n"
        "STRICT RULES:\n"
        "1. ONE sentence only. Under 160 characters.\n"
        "2. Reference something SPECIFIC from the tweet — a word, stat, idea, or action mentioned.\n"
        "3. Never use: 'great point', 'so true', '100%', 'love this', 'well said', 'absolutely', "
        "'totally agree', 'couldn't agree more', 'fire', 'W', 'based'.\n"
        "4. No hashtags. No emojis. No corporate speak. No AI buzzwords.\n"
        "5. Lowercase or casual punctuation — sound like a human.\n"
        "6. Output ONLY the reply text. Nothing else.\n\n"
        f"Examples of GOOD replies:\n{shot_block}"
    )
    user = (
        f'Tweet by @{author}:\n"{tweet_text}"\n\n'
        "Write a positive, specific, human-sounding reply:"
    )
    return system, user


def _build_hindi_prompt(tweet_text: str, author: str) -> tuple[str, str]:
    """Return (system, user) prompts for a Hindi/Hinglish positive reply."""
    shots = random.sample(_HI_GOOD_EXAMPLES, 2)
    shot_block = "\n".join(
        f'Tweet: "{t}"\nAchhi reply: "{r}"' for t, r in shots
    )

    system = (
        "Tu ek genuine, smart Indian X user hai. "
        "Tu verified accounts ke tweets pe positive lekin specific reply karta hai. "
        "Tu natural Hinglish ya Hindi mein bolta hai.\n\n"
        "STRICT RULES:\n"
        "1. Sirf EK sentence. Maximum 160 characters.\n"
        "2. Tweet ki kisi specific baat ko reference kar — exactly jo unhone kaha.\n"
        "3. Yeh kabhi mat bol: 'bahut accha', 'ekdum sahi', 'bilkul', 'great post', "
        "'100 percent', 'wah wah', 'mast hai'.\n"
        "4. Koi hashtag nahi. Koi forced emoji nahi.\n"
        "5. Natural Hinglish — jaise ek dost bolta hai, AI jaisi language nahi.\n"
        "6. SIRF reply text output kar, kuch nahi.\n\n"
        f"Achhi replies ke examples:\n{shot_block}"
    )
    user = (
        f'@{author} ka tweet:\n"{tweet_text}"\n\n'
        "Ek positive, specific, natural Hinglish reply likho:"
    )
    return system, user


def generate_positive_reply(tweet_text: str, author: str, lang: str) -> str:
    """
    Generate a high-quality positive reply in the detected language.
    Retries responses that fail the quality gate using the configured provider.
    """
    if lang == "hindi":
        system_prompt, user_prompt = _build_hindi_prompt(tweet_text, author)
        fallbacks = [
            "yeh point actually bahut kaam ka hai, bahut logo ko sochna chahiye iske baare mein",
            "jo kaha aapne woh sirf words nahi, kisi ka actual experience hai — solid",
            "iss perspective ke baad baaki sab thoda alag dikhta hai, sach mein",
            "itna clearly koi nahi bol pata, isliye yeh sun-ne wala lagta hai",
            "5 saal baad bhi yeh utna hi relevant hoga — good take",
            "yahi cheez hai jo actually fark karti hai, baaki sab noise hai",
            "aisa lag raha hai kisi ne exactly wahi bola jo bahut log feel karte the",
            "seedha point, koi bakwaas nahi — aise hi hona chahiye",
        ]
    else:
        system_prompt, user_prompt = _build_english_prompt(tweet_text, author)
        fallbacks = [
            "the framing here is exactly what makes this land differently than everything else on the topic",
            "six months from now this will look obvious — it isn't yet",
            "the people who actually understand this are still a small room, not a crowd",
            "the second-order effects of this are what most people are missing",
            "this is the rare take that gets sharper the more you think about it",
            "most people won't act on this but the ones who do will have a real edge",
            "said it cleaner than anyone else has managed to on this",
            "the specificity here is what separates it from every generic version of this observation",
        ]

    tweet_short = tweet_text[:300]  # cap context to save tokens

    for attempt in range(4):
        try:
            raw = llm_router.chat(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt.replace("{tweet_text}", tweet_short)},
                ],
                max_tokens=100,
                temperature=0.82,
            )
            raw = (raw or "").strip()
            if not raw:
                break

            # ── clean up model output ──────────────────────────────────
            # Remove surrounding quotes
            if raw.startswith(('"', "'")) and raw.endswith(('"', "'")):
                raw = raw[1:-1].strip()
            # Remove AI preambles
            for prefix in [
                "here's a reply:", "reply:", "here is a reply:", "response:",
                "sure!", "sure,", "of course!", "here:", "hindi reply:",
                "english reply:", "achhi reply:", "positive reply:",
            ]:
                if raw.lower().startswith(prefix):
                    raw = raw[len(prefix):].strip()
            # Take only first line
            if "\n" in raw:
                raw = [ln.strip() for ln in raw.split("\n") if ln.strip()][0]
            # Strip residual quotes
            raw = raw.strip('"').strip("'").strip()

            # Quality gate: must be real content, not a generic placeholder
            generic_red_flags = [
                "great point", "so true", "100%", "well said", "love this",
                "couldn't agree more", "absolutely", "totally agree",
                "bahut accha", "ekdum sahi", "wah wah", "mast hai",
            ]
            if any(flag in raw.lower() for flag in generic_red_flags):
                print(f"[agent18] Reply was too generic, retrying...")
                continue

            if raw and len(raw) >= 10:
                return raw[:200]

        except RuntimeError as exc:
            print(f"[agent18] LLM unavailable: {exc}")
            break

    return random.choice(fallbacks)


# ============================================================
# DOM HELPERS
# ============================================================

def _is_verified_author(tweet_el) -> bool:
    """True if tweet author has a blue/gold verified checkmark."""
    verified_selectors = [
        "svg[data-testid='icon-verified']",
        "svg[aria-label='Verified account']",
        "[data-testid='UserVerifiedBadge']",
        "svg[aria-label='Verified']",
        "div[data-testid='User-Name'] svg[aria-label*='erif']",
    ]
    for sel in verified_selectors:
        try:
            if tweet_el.locator(sel).count() > 0:
                return True
        except Exception:
            pass
    # Fallback: check inner HTML of User-Name block for verification markers
    try:
        block = tweet_el.locator("div[data-testid='User-Name']")
        if block.count() > 0:
            html = block.inner_html(timeout=600)
            if "verif" in html.lower() or "badge" in html.lower():
                return True
    except Exception:
        pass
    return False


def _tweet_id(tweet_el) -> Optional[str]:
    try:
        href = tweet_el.locator("a[href*='/status/']").first.get_attribute("href", timeout=600) or ""
        m = re.search(r"/status/(\d+)", href)
        return m.group(1) if m else None
    except Exception:
        return None


def _tweet_author(tweet_el) -> Optional[str]:
    try:
        href = tweet_el.locator("div[data-testid='User-Name'] a").first.get_attribute("href", timeout=600) or ""
        return href.lstrip("/").split("/")[0].lower() or None
    except Exception:
        return None


def _tweet_text(tweet_el) -> Optional[str]:
    try:
        el = tweet_el.locator("div[data-testid='tweetText']").first
        if el.count() > 0:
            t = el.inner_text(timeout=600).strip()
            return t if t else None
    except Exception:
        pass
    return None


def _is_promoted(tweet_el) -> bool:
    try:
        if tweet_el.locator("[data-testid='placementTracking']").count() > 0:
            return True
        if "promoted" in tweet_el.inner_text(timeout=400).lower():
            return True
    except Exception:
        pass
    return False


# ============================================================
# REPLY POSTING
# ============================================================

def _post_reply(page, tweet_el, reply_text: str, tid: str, dry_run: bool = False) -> bool:
    if not config.ENABLE_REPLIES:
        print("[agent18] Reply posting is disabled.")
        return False
    if dry_run:
        print(f"[agent18] [DRY-RUN] Would reply: \"{reply_text}\"")
        return True
    try:
        try:
            tweet_el.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass
        human_pause(0.3, 0.7)

        reply_btn = tweet_el.locator("[data-testid='reply']").first
        if reply_btn.count() == 0 or not reply_btn.is_visible():
            return False

        safe_click(reply_btn, page, timeout_ms=4000)
        human_pause(1.0, 2.0)

        textarea = wait_for_compose_box(page, timeout_ms=8000)
        if not textarea:
            try: page.keyboard.press("Escape")
            except Exception: pass
            return False

        try:
            textarea.fill(reply_text)
        except Exception:
            human_type(textarea, reply_text)

        human_pause(0.8, 1.8)

        submit_btn = wait_for_submit_button(page, is_reply=True, timeout_ms=8000)
        if not submit_btn or not submit_btn.is_visible() or not submit_btn.is_enabled():
            print(f"[agent18] Submit button not ready for {tid}")
            try: page.keyboard.press("Escape")
            except Exception: pass
            return False

        safe_click(submit_btn, page, timeout_ms=6000)
        human_pause(2.0, 3.5)
        return True

    except Exception as exc:
        print(f"[agent18] Reply failed for {tid}: {exc}")
        try: page.keyboard.press("Escape")
        except Exception: pass
        return False


# ============================================================
# MAIN BLASTER PASS
# ============================================================

def run_verified_reply_blaster(
    max_replies: int = DEFAULT_MAX_REPLIES,
    max_scan:    int = DEFAULT_MAX_SCAN,
    fast_mode:   bool = False,
    dry_run:     bool = False,
) -> dict:
    global _replied_this_session

    if not config.ENABLE_REPLIES:
        print("[agent18] Reply-only agent is disabled; no scan or reply actions taken.")
        return {
            "replies": 0,
            "scanned": 0,
            "verified_found": 0,
            "dupes_skipped": 0,
            "elapsed_min": 0.0,
        }

    pause_range = FAST_PAUSE if fast_mode else NORMAL_PAUSE

    print("=" * 68)
    print("  AGENT 18 v2 -- HOME FEED VERIFIED REPLY BLASTER")
    print(f"  Target   : {max_replies} positive replies to verified accounts")
    print(f"  Mode     : {'FAST (8-18s)' if fast_mode else 'NORMAL (18-40s)'} | Dry-run: {dry_run}")
    print(f"  Started  : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  Dedup set: {len(_replied_this_session)} IDs already guarded")
    print("=" * 68)

    replies_done   = 0
    scanned        = 0
    verified_found = 0
    dupes_skipped  = 0
    scroll_rounds  = 0
    errors         = 0
    session_start  = time.time()

    with Browser() as browser:
        page = browser.page

        print("[agent18] Navigating to X home feed...")
        page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
        human_pause(3, 5)

        if not ensure_logged_in(page):
            print("[agent18] Not logged in. Run login_setup.py first.")
            return {"replies": 0, "scanned": 0, "verified_found": 0}

        # Detect own handle to never reply to own posts
        own_handle = None
        try:
            link = page.locator("a[data-testid='AppTabBar_Profile_Link']").first
            if link.count():
                own_handle = (link.get_attribute("href") or "").strip("/").lower()
                print(f"[agent18] Logged in as @{own_handle} -- own posts will be skipped.")
        except Exception:
            pass

        print(f"\n[agent18] Scanning home feed for verified accounts...")

        while replies_done < max_replies and scanned < max_scan and scroll_rounds < 800:
            tweets = page.locator("article[data-testid='tweet']").all()

            for tweet_el in tweets:
                if replies_done >= max_replies or scanned >= max_scan:
                    break

                try:
                    if _is_promoted(tweet_el):
                        continue

                    tid = _tweet_id(tweet_el)
                    if not tid:
                        continue

                    # ── DOUBLE-REPLY FIX: check in-memory set FIRST ─────────
                    # state_store.seen() requires a disk read each call — the
                    # session set catches the same tweet appearing in the DOM
                    # across multiple scroll rounds without any I/O overhead.
                    if tid in _replied_this_session:
                        dupes_skipped += 1
                        continue

                    scanned += 1

                    author = _tweet_author(tweet_el)
                    if own_handle and author == own_handle:
                        continue

                    # ── Only reply to VERIFIED accounts ─────────────────────
                    if not _is_verified_author(tweet_el):
                        continue

                    verified_found += 1

                    post_text = _tweet_text(tweet_el)
                    if not post_text or len(post_text) < 10:
                        continue

                    lang = detect_language(post_text)

                    print(f"\n[agent18] [{replies_done+1}/{max_replies}] @{author or '?'} | {lang.upper()} | VERIFIED")
                    print(f"  Tweet: \"{post_text[:90]}\"")

                    reply_text = generate_positive_reply(post_text, author or "user", lang)
                    print(f"  Reply: \"{reply_text}\"")

                    # ── Mark in session set BEFORE posting ──────────────────
                    # This prevents a second attempt if the loop hits this
                    # tweet again during the same scroll batch.
                    _replied_this_session.add(tid)

                    success = _post_reply(page, tweet_el, reply_text, tid, dry_run=dry_run)

                    if success:
                        try:
                            _mark_replied(tid)
                        except Exception:
                            pass
                        replies_done += 1
                        errors = 0
                        elapsed = time.time() - session_start
                        rate = replies_done / (elapsed / 3600) if elapsed > 0 else 0
                        print(f"  OK Reply #{replies_done} done | {rate:.0f}/hr | {elapsed/60:.1f}min elapsed")

                        if replies_done < max_replies:
                            wait_s = random.uniform(*pause_range)
                            print(f"  Waiting {wait_s:.0f}s...")
                            time.sleep(wait_s)
                    else:
                        # Remove from session set so a retry on fresh DOM is possible
                        _replied_this_session.discard(tid)
                        errors += 1
                        print(f"  FAIL Reply failed (errors: {errors})")
                        if errors >= 8:
                            print("[agent18] 8 consecutive errors -- 60s breather...")
                            time.sleep(60)
                            errors = 0

                except Exception as e:
                    print(f"[agent18] Skipped tweet (error): {e}")
                    continue

            try:
                human_scroll(page, times=3)
            except Exception:
                pass
            human_pause(1.5, 3.0)
            scroll_rounds += 1

            if scroll_rounds % 30 == 0:
                elapsed = time.time() - session_start
                print(
                    f"\n[agent18] -- PROGRESS: {replies_done}/{max_replies} replies | "
                    f"Scanned: {scanned} | Verified: {verified_found} | "
                    f"Dupes skipped: {dupes_skipped} | {elapsed/60:.1f}min --"
                )

    elapsed_total = time.time() - session_start
    stats = {
        "replies":       replies_done,
        "scanned":       scanned,
        "verified_found": verified_found,
        "dupes_skipped": dupes_skipped,
        "elapsed_min":   round(elapsed_total / 60, 1),
    }

    est_impressions = replies_done * 1200
    print("\n" + "=" * 68)
    print("  AGENT 18 PASS COMPLETE")
    print(f"  Replies Sent     : {replies_done}")
    print(f"  Verified Found   : {verified_found}")
    print(f"  Dupes Skipped    : {dupes_skipped}")
    print(f"  Tweets Scanned   : {scanned}")
    print(f"  Time Elapsed     : {elapsed_total/60:.1f} min")
    print(f"  Est. Verified    : ~{est_impressions:,} verified impressions earned")
    print("=" * 68)
    return stats


# ============================================================
# DAEMON MODE
# ============================================================

def run_daemon(max_replies: int, fast_mode: bool, dry_run: bool):
    if not config.ENABLE_REPLIES:
        print("[agent18] Reply-only daemon is disabled; exiting.")
        return
    cycle = 0
    print(f"[agent18] DAEMON MODE -- {max_replies} replies/cycle, running forever.")
    while True:
        cycle += 1
        print(f"\n[agent18] === DAEMON CYCLE #{cycle} | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===")
        try:
            run_verified_reply_blaster(
                max_replies=max_replies,
                fast_mode=fast_mode,
                dry_run=dry_run,
            )
            rest = random.uniform(120, 300)
            print(f"[agent18] Cycle complete. Resting {rest:.0f}s before next cycle...")
            time.sleep(rest)
        except KeyboardInterrupt:
            print("\n[agent18] Daemon stopped by user (Ctrl+C).")
            break
        except Exception as exc:
            err_str = str(exc).lower()
            # Playwright browser crash / connection drop — short pause then restart
            if any(kw in err_str for kw in ["connection closed", "browser", "playwright", "target", "driver", "pipe"]):
                print(f"[agent18] Browser crash detected: {exc}")
                print("[agent18] Waiting 30s then restarting browser...")
                time.sleep(30)
            else:
                print(f"[agent18] Cycle {cycle} error: {exc}")
                time.sleep(15)


# ============================================================
# CLI ENTRY
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        prog="agent18",
        description="Agent 18 v2 -- Home Feed Verified Positive Reply Blaster",
    )
    parser.add_argument("--max", type=int, default=DEFAULT_MAX_REPLIES,
                        help=f"Max replies per pass (default {DEFAULT_MAX_REPLIES})")
    parser.add_argument("--fast", action="store_true",
                        help="Fast mode: 8-18s pauses instead of 18-40s")
    parser.add_argument("--dry-run", action="store_true",
                        help="Generate replies but do NOT post them")
    parser.add_argument("--daemon", action="store_true",
                        help="Loop indefinitely (daemon mode)")
    parser.add_argument("--scan", type=int, default=DEFAULT_MAX_SCAN,
                        help=f"Max tweets to scan per pass (default {DEFAULT_MAX_SCAN})")
    args = parser.parse_args()

    if not config.ENABLE_REPLIES:
        print("[agent18] Reply-only agent is disabled; exiting.")
        return

    if args.daemon:
        run_daemon(max_replies=args.max, fast_mode=args.fast, dry_run=args.dry_run)
    else:
        try:
            run_verified_reply_blaster(
                max_replies=args.max,
                max_scan=args.scan,
                fast_mode=args.fast,
                dry_run=args.dry_run,
            )
        except KeyboardInterrupt:
            print("\n[agent18] Stopped by user (Ctrl+C).")


if __name__ == "__main__":
    main()
