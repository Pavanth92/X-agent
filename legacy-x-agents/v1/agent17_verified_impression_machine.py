# -*- coding: utf-8 -*-
"""
agent17_verified_impression_machine.py
========================================
MAXIMUM VERIFIED IMPRESSIONS — X Premium Plus Monetization Sprint

WHAT COUNTS for Verified Impressions Payout (Oct 2026):
  ✅ Original tweets (text posts)
  ✅ Quote Tweets (original content that reaches author's verified audience)
  ❌ Replies (do NOT count — never waste impressions here)

YOUR PLAN — 3 PHASES:
  PHASE 1: Verified Timeline Engagement (warmup — likes + smart replies in right language)
            → Hindi tweets get Hindi replies
            → Hinglish tweets get Hinglish replies
            → English tweets get English replies
            → Replies are ALWAYS positive, warm, and a bit funny

  PHASE 2: 50–60 Original Tweet Burst
            → Original posts use gradually increasing 10-post gap tiers
            → Mix of Gen-Z humor, facts, hot takes, and QTs of viral accounts
            → AI-generated images on ~70% of posts for 2–3x impression boost

  PHASE 3: Quote Tweet Engagement
            → QT 15–20 mega-verified accounts (Elon, sama, etc.)
            → Each QT reaches 60–80% verified audiences = 5K–50K verified impr per QT

TARGET: 100,000+ verified impressions daily

Usage:
    python agent17_verified_impression_machine.py              # Full 3-phase loop
    python agent17_verified_impression_machine.py --fast       # Run with the configured post cadence
    python agent17_verified_impression_machine.py --dry-run    # Simulate without posting
    python agent17_verified_impression_machine.py --stats      # Show today's dashboard
    python agent17_verified_impression_machine.py --phase1     # Only timeline engagement
    python agent17_verified_impression_machine.py --phase2     # Only tweet burst
    python agent17_verified_impression_machine.py --phase3     # Only QT
    python agent17_verified_impression_machine.py --keepalive  # Infinite loop all 3 phases
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import sys
import time
from typing import List, Optional, Tuple

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None

# ── UTF-8 stdout on Windows ──────────────────────────────────────────────────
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
from posting_schedule import gap_after_post
from browser_utils import (
    Browser,
    human_pause,
    human_scroll,
    human_type,
    open_new_post_compose,
    safe_click,
    wait_for_compose_box,
    wait_for_submit_button,
)
# Optional: free image generation
try:
    from free_image_gen import generate_tweet_image as _gen_image
    IMAGE_GEN_AVAILABLE = True
except ImportError:
    IMAGE_GEN_AVAILABLE = False
    print("[agent17] Note: free_image_gen.py not found — text-only posts")

# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR     = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(BASE_DIR, "agent17_history.json")
PROFILE_DIR  = os.path.join(BASE_DIR, "browser_profile")
TWEET_LOG    = os.path.join(BASE_DIR, "posted_tweets.txt")

# ── X PREMIUM ULTRA MODE ────────────────────────────────────────────────────
# Premium Ultra gives: priority algo boost, higher rate limits, max reach
# Strategy: crank volume + QTs hard — verified impressions scale linearly
ULTRA_MODE = True

TARGET_VERIFIED_IMPRESSIONS = 150_000   # 150K daily target with Ultra boost

# Original posts use stepped 30-second gap tiers, increasing every 10 posts.
_posts_published = 0

# QTs (Phase 3) have NO gap between them.

# Posts per burst (Phase 2) — Ultra mode: maximum volume
POSTS_PER_BURST = 20

# QTs per cycle (Phase 3) — #1 highest value action with Ultra reach
QTS_PER_CYCLE = 10

# Timeline engagement (Phase 1) — brief warmup only
TIMELINE_WARMUP_MINUTES = 4    # 4 min — just enough to warm the algo

# Images disabled — pure text; Ultra reach doesn't need image boost
IMAGE_POST_PROBABILITY = 0.0
MAX_POST_CHARS = 270

# Cycle rest between full cycles (seconds)
CYCLE_REST_SECS = (60, 120)   # 1-2 min rest then next full cycle

# ============================================================
# LANGUAGE DETECTION
# ============================================================

# Common Hindi / Devanagari Unicode range
_HINDI_RANGE = re.compile(r'[\u0900-\u097F]')

# Common Hinglish indicators — Hindi words written in Roman script
_HINGLISH_WORDS = {
    "kya", "hai", "hain", "nahi", "nhi", "yaar", "bhai", "dost", "tera", "mera",
    "aur", "toh", "toh", "karo", "karna", "kar", "sab", "hoga", "hoge", "acha",
    "accha", "thik", "theek", "mat", "bhi", "phir", "fir", "hua", "hua", "raha",
    "rahi", "wala", "wale", "wali", "leke", "liye", "pata", "nata", "gaya",
    "baar", "ek", "do", "teen", "kal", "aaj", "abhi", "suno", "dekho", "chal",
    "chalo", "yeh", "ye", "wo", "woh", "mujhe", "tumhe", "usse", "usne", "unhe",
    "kyun", "kyu", "kyunki", "isliye", "tabhi", "jab", "tab", "ab", "bas",
    "bilkul", "ekdum", "zyada", "bahut", "thoda", "thodi", "sirf", "seedha",
    "seedhi", "pakka", "pucca", "lagta", "lagti", "chahiye", "chahie", "milta",
    "milti", "jaata", "jaati", "ata", "aata", "rehta", "rehti",
}


def detect_language(text: str) -> str:
    """
    Detect the primary language of a tweet.
    Returns: 'hindi' | 'hinglish' | 'english'
    """
    # Devanagari chars → Hindi
    if _HINDI_RANGE.search(text):
        return "hindi"

    # Check for Hinglish word density
    words = set(re.sub(r"[^a-z\s]", "", text.lower()).split())
    hinglish_hits = len(words & _HINGLISH_WORDS)
    if hinglish_hits >= 2 or (hinglish_hits >= 1 and len(words) <= 6):
        return "hinglish"

    return "english"


# ============================================================
# MEGA VERIFIED QT TARGETS (highest impression density)
# ============================================================

QT_MEGA_TARGETS = [
    # ── Tier 5 — Absolute mega reach ────────────────────────────
    {"handle": "elonmusk",        "tier": 5.0, "cat": "Tech/Culture"},
    {"handle": "POTUS",           "tier": 5.0, "cat": "Politics/News"},
    {"handle": "X",               "tier": 4.8, "cat": "Platform Official"},

    # ── Tier 4.5 — Heavy hitters ────────────────────────────────
    {"handle": "sama",            "tier": 4.5, "cat": "AI/OpenAI"},
    {"handle": "OpenAI",          "tier": 4.5, "cat": "AI Official"},
    {"handle": "BillAckman",      "tier": 4.5, "cat": "Finance/Macro"},
    {"handle": "zerohedge",       "tier": 4.5, "cat": "Finance News"},
    {"handle": "MarioNawfal",     "tier": 4.5, "cat": "Breaking News"},
    {"handle": "PopBase",         "tier": 4.5, "cat": "Viral Culture"},
    {"handle": "BreakingNews",    "tier": 4.5, "cat": "Breaking News"},

    # ── Tier 4.0 — Very high verified reach ─────────────────────
    {"handle": "karpathy",        "tier": 4.0, "cat": "AI/Research"},
    {"handle": "paulg",           "tier": 4.0, "cat": "Startups/YC"},
    {"handle": "naval",           "tier": 4.0, "cat": "Philosophy/Tech"},
    {"handle": "lexfridman",      "tier": 4.0, "cat": "Podcasts/AI"},
    {"handle": "unusual_whales",  "tier": 4.0, "cat": "Markets"},
    {"handle": "WatcherGuru",     "tier": 4.0, "cat": "Crypto/Markets"},
    {"handle": "DailyLoud",       "tier": 4.0, "cat": "Viral News"},
    {"handle": "GaryVee",         "tier": 4.0, "cat": "Entrepreneurship"},
    {"handle": "MrBeast",         "tier": 4.0, "cat": "Viral Creator"},
    {"handle": "coindesk",        "tier": 4.0, "cat": "Crypto News"},

    # ── Tier 3.5 — High density verified audiences ──────────────
    {"handle": "AndrewYNg",       "tier": 3.5, "cat": "AI Education"},
    {"handle": "ylecun",          "tier": 3.5, "cat": "AI/Meta"},
    {"handle": "pmarca",          "tier": 3.5, "cat": "VC/Tech"},
    {"handle": "levelsio",        "tier": 3.5, "cat": "Indie/Tech"},
    {"handle": "garrytan",        "tier": 3.5, "cat": "YC President"},
    {"handle": "rowancheung",     "tier": 3.5, "cat": "AI News"},
    {"handle": "TansuYegen",      "tier": 3.5, "cat": "Tech Curated"},
    {"handle": "chamath",         "tier": 3.5, "cat": "VC/All-In"},
    {"handle": "RayDalio",        "tier": 3.5, "cat": "Macro/Economy"},
    {"handle": "TrungTPhan",      "tier": 3.5, "cat": "Business Wit"},
    {"handle": "ShaanVP",         "tier": 3.5, "cat": "Business/Growth"},
    {"handle": "nikhilkamathcio", "tier": 3.5, "cat": "Zerodha/Finance"},
    {"handle": "ScottGalloway",   "tier": 3.5, "cat": "Business/Media"},
    {"handle": "benedictevans",   "tier": 3.5, "cat": "Tech Analysis"},
    {"handle": "balajis",         "tier": 3.5, "cat": "Tech/Crypto"},
    {"handle": "dhh",             "tier": 3.5, "cat": "Dev/Business"},

    # ── Tier 3.0 — Indian verified dense audience ────────────────
    {"handle": "kunalb11",        "tier": 3.0, "cat": "Founders/Fintech"},
    {"handle": "Nithin0dha",      "tier": 3.0, "cat": "Trading/Zerodha"},
    {"handle": "anandmahindra",   "tier": 3.0, "cat": "India/Business"},
    {"handle": "narendramodi",    "tier": 3.0, "cat": "India/Politics"},
    {"handle": "GergelyOrosz",    "tier": 3.0, "cat": "Engineering"},
    {"handle": "swyx",            "tier": 3.0, "cat": "Dev/AI"},
    {"handle": "gregisenberg",    "tier": 3.0, "cat": "Indie/Startups"},
]

# ============================================================
# ORIGINAL TWEET CONTENT ENGINE
# ============================================================

# Content mix: 50% shitposting, 25% news/facts, 25% motivation/hot takes
# Weighted pool — pick type first, then seed

_SHITPOST_SEEDS = [
    # Gen-Z relatable
    "Write a chaotic shitpost about being broke at 21 but still ordering takeout. Lowercase, no hashtags. Under 220 chars.",
    "Write a funny tweet about checking your bank balance and immediately regretting it. Under 220 chars.",
    "Write a shitpost about your sleep schedule being a war crime. Chaotic 21yo energy. Under 220 chars.",
    "Write a tweet about the 3am youtube rabbit hole that ends with conspiracy theories. Under 220 chars.",
    "Write a funny tweet about falling asleep at 5am and waking up confused about what day it is. Under 220 chars.",
    "Write a shitpost about studying all night and blanking during the exam. Under 220 chars.",
    "Write a savage tweet about group projects where one person does everything. Under 220 chars.",
    "Write a tweet about the professor who assigns work like students don't have 6 other classes. Under 220 chars.",
    "Write a funny tweet about opening your laptop to study but ending up on Twitter for 3 hours. Under 220 chars.",
    "Write a shitpost about last-minute panic that produces better work than 2 weeks of planning. Under 220 chars.",
    "Write a shitpost about your screen time report being a personal attack. Under 220 chars.",
    "Write a funny tweet about putting your phone down and picking it back up 4 seconds later. Under 220 chars.",
    "Write a tweet about scrolling reels for 2 hours then complaining about having no time. Under 220 chars.",
    "Write a funny tweet about seeing 'typing...' disappear and the existential dread that follows. Under 220 chars.",
    "Write a chaotic shitpost about eating at 3am like it's a scheduled meal. Under 220 chars.",
    "Write a funny tweet about opening the fridge 6 times hoping new food spawns. Under 220 chars.",
    "Write a tweet about surviving on maggi and chai and calling it a balanced diet. Under 220 chars.",
    "Write a shitpost about ordering food at midnight and feeling immediately judged. Under 220 chars.",
    "Write a funny tweet about AI being confident about something completely wrong. Under 220 chars.",
    "Write a shitpost about being a developer who googles everything including hello world. Under 220 chars.",
    "Write a tweet about npm install taking longer than the actual project deadline. Under 220 chars.",
    "Write a funny tweet about AI replacing every job except the one that manages AI. Under 220 chars.",
    "Write a tweet about salary credited — balance visited for 2 minutes and left. Under 220 chars.",
    "Write a shitpost about UPI making spending feel fake until the month-end reality check. Under 220 chars.",
    "Write a funny tweet about the economy being so bad impulse purchases need a business case. Under 220 chars.",
    "Write a shitpost about paying for a gym membership not used in 5 months. Under 220 chars.",
    "Write a tweet about the gym arc lasting exactly 4 days before the couch reclaims you. Under 220 chars.",
    "Write a shitpost about downloading productivity apps and never opening them. Under 220 chars.",
    "Write a funny tweet about telling yourself 'I'll start tomorrow' for the 47th consecutive day. Under 220 chars.",
    "Write a tweet about the 'new era' that lasts 3 days before old habits return. Under 220 chars.",
    "Write a shitpost about being 21 and having absolutely no plan. Chaotic but funny. Under 220 chars.",
    "Write a funny tweet about how being 21 is just pretending to be an adult hoping nobody notices. Under 220 chars.",
    "Write a tweet about the plot twist that everyone is just winging it with varying confidence. Under 220 chars.",
    "Write a savage tweet about internship rejection emails arriving before your alarm. Under 220 chars.",
    "Write a shitpost about applying to 50 jobs and getting ghosted by all. Relatable humor. Under 220 chars.",
    "Write a tweet about job listings wanting 10 skills for an entry-level role paying 18k a month. Under 220 chars.",
    "Write a funny tweet about LinkedIn being a performance art installation. Under 220 chars.",
    "Write a chaotic absurd observation about modern life that makes people go 'lol true'. Under 220 chars.",
    "Write a tweet about the confidence of someone who parks diagonally and walks away like a king. Under 220 chars.",
    "Write a shitpost about wifi dropping at the worst possible moment. Pure rage humor. Under 220 chars.",
    "Write a tweet about the audacity of a phone dying at 4% with no charger nearby. Under 220 chars.",
    "Write a tweet about overthinking a text for 20 minutes and sending 'k'. Under 220 chars.",
    "Write a funny tweet about your brain replaying every embarrassing thing at 3am in 4K. Under 220 chars.",
    "Write a shitpost about saying 'on my way' while still lying in bed in full darkness. Under 220 chars.",
    "Write a tweet about making plans enthusiastically and regretting the second the day arrives. Under 220 chars.",
    "Write a funny tweet about the pressure of relatives asking about career plans at every family event. Under 220 chars.",
    "Write a shitpost about how summer in India feels like the sun has a personal grudge against you. Under 220 chars.",
    "Write a funny tweet about your code working on the first try and the pure terror that follows. Under 220 chars.",
    "Write a shitpost about the gap between your ambitions and your actual daily schedule. Under 220 chars.",
    "Write a funny tweet about adulting being just a series of googling things you should already know. Under 220 chars.",
]

_FACTS_SEEDS = [
    # Science facts
    "Write a mind-blowing science fun fact. Start with 'fun fact:'. Casual lowercase, no hashtags. Under 200 chars.",
    "Write a wild biology or animal fact that makes people go 'wait what'. Casual lowercase. Under 200 chars.",
    "Write a surprising space or physics fact that sounds completely unreal. Start with 'fun fact:'. Under 200 chars.",
    "Write a mind-blowing psychology fact about how the human brain works. Casual. Under 200 chars.",
    "Write a shocking history fact that most people don't know. Start with 'fun fact:'. Under 200 chars.",
    "Write a wild fact about the ocean or deep sea that sounds fake but is real. Under 200 chars.",
    "Write a surprising fact about how the human body works. Start with 'fun fact:'. Under 200 chars.",
    "Write a mind-blowing fact about time, age, or how old something is. Casual tone. Under 200 chars.",
    # Money / Economy facts
    "Write a surprising fact about money, wealth, or the economy that sounds fake but is true. Under 200 chars.",
    "Write a wild fact about how billionaires or big companies actually work. Casual. Under 200 chars.",
    "Write a shocking fact about income inequality or global wealth distribution. Under 200 chars.",
    "Write a surprising fact about the Indian economy or stock market that most people don't know. Under 200 chars.",
    # Tech / AI facts
    "Write a mind-blowing fact about AI, the internet, or big tech that most people don't know. Under 200 chars.",
    "Write a shocking fact about how much data the internet generates every minute. Casual. Under 200 chars.",
    "Write a surprising fact about how early or how late a famous tech company was founded. Under 200 chars.",
    # News angle facts
    "Write a surprising geopolitical or world news fact that most people don't know. Casual. Under 200 chars.",
    "Write a wild fact about a current technology trend — AI, crypto, EVs, or space. Under 200 chars.",
]

_MOTIVATION_SEEDS = [
    # Hustle hot takes
    "Write a hot take on hustle culture that will get people nodding and debating. No clichés. Under 220 chars.",
    "Write a punchy tweet about why most people never start what they always talk about. Under 200 chars.",
    "Write a tweet about the real difference between successful people and everyone else. Punchy, no fluff. Under 200 chars.",
    "Write a tweet about one underrated truth about life most people figure out too late. Under 200 chars.",
    "Write a sharp tweet about why discipline beats motivation every single time. Under 200 chars.",
    "Write a tweet about the one habit that separates people who grow from people who stay stuck. Under 200 chars.",
    "Write a contrarian tweet about why 'following your passion' is actually terrible advice. Under 220 chars.",
    "Write a punchy tweet about why your environment matters more than your willpower. Under 200 chars.",
    # Mindset
    "Write a tweet about how comparison is the reason most people never feel successful. Under 220 chars.",
    "Write a sharp observation about why people stay in their comfort zone forever. Honest, not preachy. Under 220 chars.",
    "Write a tweet about the thing nobody tells you about working hard — the real cost. Under 200 chars.",
    "Write a punchy tweet about why starting messy is better than waiting for perfect. Under 200 chars.",
    "Write a tweet about the one mindset shift that changes everything. Short, punchy, no hashtags. Under 200 chars.",
    # Career / Money motivation
    "Write a tweet about why building skills beats chasing titles in your 20s. Punchy. Under 200 chars.",
    "Write a tweet about the uncomfortable truth about getting rich slowly. Under 200 chars.",
    "Write a hot take on why most people's '5-year plan' is actually just anxiety with a spreadsheet. Under 220 chars.",
    "Write a motivational tweet about what happens when you stop caring what people think. Under 200 chars.",
    "Write a punchy tweet about the one thing that separates people who build things from those who just talk. Under 200 chars.",
]

def _pick_seed() -> str:
    return random.choice(config.TECH_POST_SEEDS)

# Keep VIRAL_SEEDS as alias for backward compat
VIRAL_SEEDS = _SHITPOST_SEEDS + _FACTS_SEEDS + _MOTIVATION_SEEDS

STYLE_EXAMPLES = [
    "my brain has 47 tabs open and one of them is playing the windows xp startup sound",
    "being an adult is just googling symptoms and then deciding to drink water",
    "my bank balance is giving character development",
    "the confidence i have after doing absolutely no research needs to be studied",
    "productivity hack: panic with a deadline",
    "my toxic trait is thinking one good day means my entire life is fixed",
    "i said 'on my way' while still deciding what to wear",
    "my alarm and i are in a long-term enemies-to-lovers arc",
    "the fridge has the same food as 10 minutes ago but we check again",
    "i have the financial discipline of a raccoon near an open dustbin",
    "my camera roll is 80% screenshots i'll never open again",
    "i don't procrastinate. i let tasks marinate until they become emergencies",
    "my brain at 2am: let's revisit every awkward thing you said in 2017",
    "if overthinking burned calories i'd be a professional athlete",
    "i have premium anxiety with a free trial of confidence",
    "my personality is 30% memes, 30% snacks, 40% avoiding one email",
    "i have entered my 'let's see what happens' era because planning clearly failed",
    "the gap between my ambitions and my actual daily output could fit a continent",
    "my life is 10% strategy and 90% trying to remember the strategy",
    "the most powerful sentence is 'no worries, we can do it tomorrow'",
    "fun fact: sharks existed before trees. the ocean chose violence first.",
    "fun fact: octopuses have 3 hearts. must be nice to have backups when one gives up.",
    "salary came in. account balance stopped by to say hi then left.",
    "AI is replacing developers but still can't centre a div. we're safe for now.",
]

_FALLBACK_POOL = [
    "nobody talks about how 'i'll do it later' is just 'i won't do it' wearing a disguise",
    "me at 10pm: sleep early tonight. me at 3:47am: deep in a documentary about deep sea creatures",
    "my sleep schedule is just a random number generator and i have accepted this",
    "nobody told me existing would cost this much at 21",
    "your brain at 3am: let's rewatch every embarrassing thing from 2019 in 4K",
    "internship rejection email arrived before my alarm. incredible start to the day",
    "me at 11:59pm submitting work i started at 11:43pm and calling it effort",
    "mondays keep showing up like they're on the guest list",
    "my gym membership and i are in a very one-sided relationship",
    "me explaining to nobody why i'm awake at 4am: the algorithm made valid points",
    "being 21 is just improvising with confidence and zero preparation",
    "my bank account is writing fiction at this point",
    "sent 'on my way' and was still horizontal. classic.",
    "the delivery driver is the most consistent relationship in my life rn",
    "fun fact: bees recognise human faces. the bee from 2021 remembers you tripping.",
    "wifi password changed and nobody told me. this is betrayal.",
    "my 5-year plan: survive dinner tonight",
    "people who wake up at 6am without an alarm are built different and i fear them",
    "ceo of leaving texts on read for 3 days then sending 'omg just saw this lol'",
    "the plot twist of being 21 is discovering that everyone is also winging it",
    "my screen time report should come with a therapist recommendation",
    "if overthinking counted as exercise i'd be an olympic athlete by now",
    "group project reality: one hero, four spectators reviewing the doc",
    "checking my phone 8 seconds after putting it down is my cardio",
    "being 21 means googling 'is this normal' about literally everything",
    "eating instant noodles at 1am and pretending this is temporary",
    "fun fact: honey never expires. neither does the anxiety from that text i sent in 2020.",
    "i've been 'about to start studying' for 3 hours now",
    "i said i'd go to the gym today. i did not go to the gym today.",
    "my brain has 2 settings: completely empty or full existential crisis documentary",
    "salary came in. account balance stopped by to say hi then left. 💀",
    "the scariest notification is your bank app sending a monthly summary",
    "AI is replacing developers but still can't centre a div. we're safe for now.",
    "fun fact: cleopatra lived closer in time to the moon landing than to the pyramids being built",
    "fun fact: a group of flamingos is called a flamboyance and that is peak branding",
    "the most dangerous hour is 11pm because every impulse decision happens then",
    "i am living proof that panic is a valid productivity strategy",
    "my notes app is a graveyard of ideas i'll never act on",
    "i keep buying notebooks like the next one will contain a new personality",
    "i want to be financially responsible without becoming emotionally unavailable to fries",
    "my life needs fewer plot twists and more direct deposit notifications",
    "i have two moods: let's build an empire and let's lie down on the floor",
    "somewhere between ambition and exhaustion i opened another tab",
    "the vibes are immaculate but the logistics are in shambles",
    "checked bank balance. it laughed at me and closed.",
    "my comfort zone has excellent snacks and terrible long-term strategy",
]

# ============================================================
# HISTORY & DEDUP SYSTEM
# ============================================================

_all_posted_texts: set = set()
_fallback_used: set = set()


def _load_history() -> dict:
    global _all_posted_texts
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for entry in data.get("posts", []):
                    _all_posted_texts.add(entry.get("text", "").strip().lower())
                return data
        except Exception:
            pass
    if os.path.exists(TWEET_LOG):
        try:
            with open(TWEET_LOG, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("---") and not line.startswith("#"):
                        if "]" in line and line.startswith("["):
                            txt = line.split("]", 1)[1].strip()
                        else:
                            txt = line
                        if txt:
                            _all_posted_texts.add(txt.strip().lower())
        except Exception:
            pass
    return {"posts": [], "qts": [], "replies": [], "dates": {}}


def _today_key() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d")


def _get_today_stats() -> dict:
    data = _load_history()
    return data.get("dates", {}).get(_today_key(), {
        "posts": 0, "qts": 0, "replies": 0, "est_verified_impr": 0
    })


def _save_post(text: str, had_image: bool = False):
    global _all_posted_texts
    _all_posted_texts.add(text.strip().lower())
    data = _load_history()
    data.setdefault("posts", []).append({
        "text": text, "had_image": had_image,
        "ts": datetime.datetime.now().isoformat()
    })
    data["posts"] = data["posts"][-5000:]
    td = _today_key()
    data.setdefault("dates", {}).setdefault(td, {
        "posts": 0, "qts": 0, "replies": 0, "est_verified_impr": 0
    })
    data["dates"][td]["posts"] += 1
    # With 90-150s gaps, 12K followers × 50% reach = ~3,000-6,000 verified impr/post
    # Image posts get 2-3x: ~6,000-9,000 verified impr/post
    impr_per_post = 6000 if not had_image else 9000
    data["dates"][td]["est_verified_impr"] += impr_per_post
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    try:
        with open(TWEET_LOG, "a", encoding="utf-8") as f:
            ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            img_tag = " [+IMG]" if had_image else ""
            f.write(f"[{ts}]{img_tag}  {text}\n")
    except Exception:
        pass


def _save_qt(tweet_id: str, author: str, qt_text: str):
    data = _load_history()
    data.setdefault("qts", []).append({
        "tweet_id": tweet_id, "author": author, "qt_text": qt_text,
        "ts": datetime.datetime.now().isoformat()
    })
    td = _today_key()
    data.setdefault("dates", {}).setdefault(td, {
        "posts": 0, "qts": 0, "replies": 0, "est_verified_impr": 0
    })
    data["dates"][td]["qts"] += 1
    # QTs on @elonmusk/@sama threads: conservative 8,000 verified impr (can be 30K-100K viral)
    data["dates"][td]["est_verified_impr"] += 8000
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _is_duplicate(candidate: str) -> bool:
    candidate_norm = candidate.strip().lower()
    if candidate_norm in _all_posted_texts:
        return True
    cand_words = set(re.sub(r'[^a-z0-9\s]', '', candidate_norm).split())
    if not cand_words:
        return False
    recent = list(_all_posted_texts)[-400:]
    for past in recent:
        past_words = set(re.sub(r'[^a-z0-9\s]', '', past).split())
        if not past_words:
            continue
        intersection = cand_words & past_words
        union = cand_words | past_words
        if union and len(intersection) / len(union) >= 0.45:
            return True
    return False


# ============================================================
# LLM CHAT
# ============================================================

def _llm_chat(system: str, user: str, max_tokens: int = 100,
              temperature: float = 0.88) -> str:
    try:
        text = llm_router.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except RuntimeError as exc:
        print(f"[agent17] LLM unavailable: {exc}")
        return ""
    return (text or "").strip().strip('"').strip("'").strip()


# ============================================================
# AI — ORIGINAL TWEET GENERATION
# ============================================================

def _generate_original_post() -> str:
    """Generate a fresh, unique, original tweet for verified impressions."""
    _load_history()
    style_sample = random.sample(
        config.TECH_POST_EXAMPLES, min(5, len(config.TECH_POST_EXAMPLES))
    )
    style_block = " | ".join(style_sample)

    system = (
        "You are an accurate, engaging X creator focused exclusively on artificial intelligence, "
        "quantum computing, and technology. Write a practical explanation, engineering lesson, "
        "verified fact, or specific insight about the supplied topic. Do not invent current events, "
        "research results, benchmarks, or capabilities.\n"
        "RULES for ALL types:\n"
        "1. Output ONLY the tweet text — no labels, no quotes, no explanation.\n"
        "2. One sentence or two short lines. Maximum 220 characters.\n"
        "3. Use a natural, concise voice. No markdown. Leave hashtags for the publisher to add.\n"
        "4. Stay strictly on AI, quantum computing, or technology.\n"
        "5. Every tweet must be completely unique — never repeat yourself."
    )
    seed = _pick_seed()
    user = (
        f"{seed}\n\n"
        f"Tone examples: {style_block}\n\n"
        f"Write ONE original tweet now:"
    )

    for attempt in range(4):
        text = _llm_chat(system, user, max_tokens=110, temperature=0.93)
        text = re.sub(r'^[\*\_\#\-\>\d\.\)\]]+\s*', '', text).strip()
        if '\n' in text:
            lines = [l.strip() for l in text.split('\n') if l.strip() and len(l.strip()) > 15]
            text = lines[0] if lines else text.split('\n')[0].strip()
        text = text.strip('"').strip("'").strip()
        if text and 15 < len(text) <= MAX_POST_CHARS and not _is_duplicate(text):
            return text
        elif _is_duplicate(text):
            print(f"[agent17] Dedup hit on attempt {attempt+1}, regenerating...")

    # Fallback
    global _fallback_used
    pool = [
        t for t in config.TECH_POST_FALLBACKS
        if t not in _fallback_used and not _is_duplicate(t)
    ]
    if not pool:
        _fallback_used.clear()
        pool = [
            t for t in config.TECH_POST_FALLBACKS if not _is_duplicate(t)
        ] or list(config.TECH_POST_FALLBACKS)
    chosen = random.choice(pool)
    _fallback_used.add(chosen)
    print("[agent17] Using fallback tweet (LLM unavailable).")
    return chosen


# ============================================================
# AI — QT HOOK GENERATION
# ============================================================

def _generate_qt_hook(tweet_text: str, author: str, category: str) -> str:
    """Generate a witty Quote Tweet hook. QTs count as original content."""
    if not re.search(
        r"\b(ai|artificial intelligence|machine learning|quantum|software|technology|tech|"
        r"developer|coding|programming|semiconductor|robotics|cybersecurity|cloud computing)\b",
        tweet_text,
        re.I,
    ):
        return ""

    system = (
        "You are a knowledgeable X creator quote-posting about AI, quantum computing, or technology. "
        "Add a factual insight or useful perspective; do not make unsupported claims. "
        "Rules:\n"
        "- Output ONLY the QT text, nothing else.\n"
        "- Under 200 characters.\n"
        "- Keep it concise and natural. No hashtags; the publisher adds relevant tags.\n"
        "- Add a useful angle, not generic praise."
    )
    user = (
        f"Quote tweeting @{author} ({category}):\n"
        f"Original tweet: \"{tweet_text[:200]}\"\n\n"
        f"Write a sharp, interesting QT text that makes people engage:"
    )
    text = _llm_chat(system, user, max_tokens=80, temperature=0.88)
    if text and len(text) >= 10:
        return config.append_relevant_hashtags(text[:200])

    qt_fallbacks = [
        "the useful question is what this changes for real users and developers.",
        "the demo is exciting; reliability in everyday workflows is the harder test.",
        "good technology coverage separates what works today from what is still a research goal.",
    ]
    return config.append_relevant_hashtags(random.choice(qt_fallbacks))


# ============================================================
# AI — MULTILINGUAL REPLY GENERATION (Phase 1)
# ============================================================

def _generate_timeline_reply(tweet_text: str, lang: str) -> str:
    """
    Generate a POSITIVE, warm, slightly funny reply in the correct language.
    Hindi → Hindi reply
    Hinglish → Hinglish reply
    English → English reply

    IMPORTANT: Replies do NOT count as verified impressions —
    but they warm up the timeline algorithm and build goodwill.
    """
    if lang == "hindi":
        system = (
            "Tum ek friendly, funny Twitter user ho. Tweet ka jawab Hindi mein do. "
            "Rules:\n"
            "- SIRF reply text likho, kuch aur nahi.\n"
            "- Maximum 120 characters.\n"
            "- Positive, warm, aur thoda funny tone — kabhi negative ya rude mat bano.\n"
            "- Hashtags mat likho. Emojis ek ya do hi use karo if suitable.\n"
            "- Simple, natural Hindi — heavy/formal nahi.\n"
            "- Real person ki tarah lagni chahiye reply."
        )
        user = f'Tweet: "{tweet_text[:280]}"\n\nHindi mein positive funny reply likho:'
        fallbacks = [
            "bilkul sahi baat hai yaar 😄",
            "yeh toh ek dum sach hai bhai",
            "haha yaar sach mein 💯",
            "ekdum relatable bhai 😅",
            "isko sun ke dil khush ho gaya",
            "yeh toh next level observation hai",
            "100% sach hai yaar",
        ]
    elif lang == "hinglish":
        system = (
            "You reply to tweets in natural Hinglish (mix of Hindi and English). "
            "Rules:\n"
            "- Output ONLY the reply text.\n"
            "- Maximum 130 characters.\n"
            "- ALWAYS positive, warm, and a bit funny — never rude, sarcastic, or negative.\n"
            "- No hashtags. One emoji okay if it fits naturally.\n"
            "- Sound like a real Indian Gen-Z person chatting casually.\n"
            "- Mix Hindi and English naturally, like how friends text."
        )
        user = f'Tweet: "{tweet_text[:280]}"\n\nHinglish mein positive funny reply likho:'
        fallbacks = [
            "yaar yeh toh too relatable hai 😄",
            "bhai sach mein aisa hi hota hai",
            "haha yeh toh 100% real hai yaar",
            "ek dum sahi pakda bhai 💯",
            "yaar yeh sun ke dil theek ho gaya",
            "bhai this is the truest thing on my timeline",
            "yaar i feel this so deeply 😅",
        ]
    else:  # english
        system = (
            "You are a friendly, funny Twitter/X user. Reply to the given tweet. "
            "Rules:\n"
            "- Output ONLY the reply text, nothing else.\n"
            "- Under 130 characters.\n"
            "- ALWAYS positive, warm, and a bit funny — never rude, sarcastic, or negative.\n"
            "- No hashtags. One emoji is fine if it fits.\n"
            "- Casual, natural, sound like a real person — not a bot.\n"
            "- Keep it simple and punchy."
        )
        user = f'Tweet: "{tweet_text[:280]}"\n\nWrite a positive, funny reply:'
        fallbacks = [
            "this is the most relatable thing I've seen today 😄",
            "honestly couldn't have said it better",
            "this hit different lol 💯",
            "said what we were all thinking",
            "accurate to an uncomfortable degree",
            "okay this genuinely made my day",
            "the accuracy of this tho 😅",
        ]

    text = _llm_chat(system, user, max_tokens=65, temperature=0.85)
    text = text.strip().strip('"').strip("'")
    if text and 5 < len(text) <= 200:
        return text

    return random.choice(fallbacks)


# ============================================================
# BROWSER ACTIONS — ORIGINAL POST WITH IMAGE
# ============================================================

def _create_triangle_post_image(output_dir: str) -> Optional[str]:
    """Create a clear 10th-class Pythagoras diagram for the post."""
    if Image is None:
        print("[agent17] PIL unavailable — posting without image")
        return None

    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, "triangle_find_x.png")

    width, height = 1200, 675
    image = Image.new("RGB", (width, height), "#F7F8FA")
    draw = ImageDraw.Draw(image)
    try:
        title_font = ImageFont.truetype("arial.ttf", 54)
        label_font = ImageFont.truetype("arial.ttf", 44)
        small_font = ImageFont.truetype("arial.ttf", 34)
    except OSError:
        title_font = label_font = small_font = ImageFont.load_default()

    draw.rounded_rectangle((35, 35, 1165, 640), radius=24, fill="#FFFFFF", outline="#CBD5E1", width=4)
    draw.text((90, 65), "10th class maths", font=title_font, fill="#111827")
    draw.text((90, 130), "Find x in this right triangle", font=small_font, fill="#475569")

    ax, ay = 330, 555
    bx, by = 330, 225
    cx, cy = 790, 555
    draw.polygon([(ax, ay), (bx, by), (cx, cy)], fill="#DBEAFE", outline="#2563EB")
    draw.line((ax, ay, bx, by), fill="#1D4ED8", width=12)
    draw.line((bx, by, cx, cy), fill="#1D4ED8", width=12)
    draw.line((cx, cy, ax, ay), fill="#1D4ED8", width=12)
    draw.rectangle((330, 515, 370, 555), fill="#F8FAFC", outline="#1D4ED8", width=5)

    draw.text((215, 355), "6", font=label_font, fill="#111827")
    draw.text((625, 575), "8", font=label_font, fill="#111827")
    draw.text((560, 350), "x", font=title_font, fill="#DC2626")
    draw.text((850, 355), "Use Pythagoras", font=small_font, fill="#334155")
    draw.text((850, 410), "a\u00b2 + b\u00b2 = c\u00b2", font=small_font, fill="#334155")

    image.save(output_path, "PNG", optimize=True)
    return output_path


def run_single_math_post(page) -> bool:
    """Post one 10th-class maths/logic question with a relevant diagram."""
    tweet_text = (
        "10th class maths: find x in this right triangle. "
        "6 and 8 are the legs. Drop your answer and method. "
        "#Maths #Education #Logic"
    )
    image_path = _create_triangle_post_image(os.path.join(BASE_DIR, "generated_media"))
    ok = _submit_original_post(page, tweet_text, image_path=image_path)
    if ok:
        _save_post(tweet_text, had_image=bool(image_path))
        _boost_post_velocity(page, tweet_text[:40])
    return ok

def _attach_image_to_compose(page, image_path: str) -> bool:
    """Attach an AI-generated image to the compose box (2-3x impression boost)."""
    try:
        file_input_selectors = [
            "input[data-testid='fileInput']",
            "input[accept*='image'][type='file']",
            "input[type='file']",
        ]
        file_input = None
        for sel in file_input_selectors:
            try:
                loc = page.locator(sel).first
                if loc and loc.count() > 0:
                    file_input = loc
                    break
            except Exception:
                continue

        if file_input is None:
            media_btn_selectors = [
                "button[aria-label='Add photos or video']",
                "div[aria-label='Add photos or video']",
                "button[data-testid='attachments']",
                "[role='button'][aria-label*='photo']",
                "[role='button'][aria-label*='media']",
            ]
            for sel in media_btn_selectors:
                try:
                    btn = page.locator(sel).first
                    if btn and btn.count() > 0 and btn.is_visible():
                        btn.click(timeout=3000)
                        human_pause(0.8, 1.5)
                        break
                except Exception:
                    continue
            for sel in file_input_selectors:
                try:
                    loc = page.locator(sel).first
                    if loc and loc.count() > 0:
                        file_input = loc
                        break
                except Exception:
                    continue

        if file_input is None:
            print("[agent17] Image attach: could not find file input")
            return False

        abs_path = str(os.path.abspath(image_path))
        file_input.set_input_files(abs_path)
        human_pause(2.0, 4.0)
        print(f"[agent17] ✓ Image attached: {os.path.basename(image_path)}")
        return True
    except Exception as e:
        print(f"[agent17] Image attach error: {e}")
        return False


def _submit_original_post(page, text: str, image_path: Optional[str] = None) -> bool:
    """Submit an original tweet (optionally with image)."""
    try:
        text = config.append_relevant_hashtags(text)
        open_new_post_compose(page)
        human_pause(1, 1.5)

        compose_box = wait_for_compose_box(page, timeout_ms=15000)
        human_type(compose_box, text)

        try:
            if not compose_box.inner_text().strip():
                compose_box.click()
                page.keyboard.type(text, delay=25)
        except Exception:
            pass

        if image_path and os.path.exists(image_path):
            human_pause(0.8, 1.2)
            attached = _attach_image_to_compose(page, image_path)
            if attached:
                human_pause(1.5, 3.0)
            else:
                print("[agent17] Image attach failed — posting text-only")

        human_pause(1.5, 2.5)

        submit_btn = None
        selectors = [
            "div[role='dialog'] button[data-testid='tweetButton']",
            "div[role='dialog'] button[data-testid='tweetButtonInline']",
            "button[data-testid='tweetButtonInline']",
            "button[data-testid='tweetButton']",
        ]
        deadline = time.time() + 20
        while time.time() < deadline and submit_btn is None:
            for sel in selectors:
                try:
                    loc = page.locator(sel)
                    for i in range(loc.count() - 1, -1, -1):
                        btn = loc.nth(i)
                        if btn.is_visible() and btn.is_enabled():
                            aria = btn.get_attribute("aria-disabled", timeout=500)
                            if aria != "true":
                                submit_btn = btn
                                break
                    if submit_btn:
                        break
                except Exception:
                    continue
            if not submit_btn:
                time.sleep(0.4)

        if submit_btn is None:
            print("[agent17] ERROR: Post button never became enabled. Skipping.")
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return False

        try:
            submit_btn.click(timeout=5000)
        except Exception:
            submit_btn.click(force=True, timeout=5000)

        human_pause(2.5, 4)
        return True

    except Exception as e:
        print(f"[agent17] Post failed: {e}")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False


# ============================================================
# PHASE 1 — VERIFIED TIMELINE ENGAGEMENT
# ============================================================

def _is_page_alive(page) -> bool:
    """Check if the browser page is still open and responsive."""
    try:
        _ = page.url
        return True
    except Exception:
        return False


def _boost_post_velocity(page, tweet_text_preview: str):
    """
    Engagement Velocity Boost — immediately after posting a tweet,
    go to your profile and like/bookmark your own latest tweet.

    WHY THIS WORKS:
    X's algorithm measures engagement velocity (likes/interactions in
    the first 5 minutes). Even 1-2 immediate interactions signal
    'this is being engaged with' → X pushes it higher in followers'
    For You and Following feeds.

    Result: Your post appears at the TOP of followers' timelines
    instead of getting buried below older content.
    """
    try:
        # Navigate to your own profile to find the latest tweet
        page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=15000)
        time.sleep(random.uniform(1.2, 2.0))

        # Find the first tweet on home feed (your latest post should be there)
        tweets = page.locator("article[data-testid='tweet']").all()
        for tweet_el in tweets[:5]:
            try:
                text_el = tweet_el.locator("[data-testid='tweetText']").first
                if not text_el or not text_el.count():
                    continue
                tweet_text = (text_el.inner_text(timeout=800) or "").strip()

                # Check if this is our own recent post (partial match)
                preview_words = set(tweet_text_preview[:40].lower().split())
                tweet_words   = set(tweet_text[:40].lower().split())
                if not (preview_words & tweet_words):
                    continue

                # Like our own tweet (signals engagement velocity to X)
                like_btn = tweet_el.locator("button[data-testid='like']").first
                if like_btn.count() and like_btn.is_visible():
                    like_btn.click(timeout=2000)
                    print(f"[Boost] ⚡ Velocity boost: liked own tweet → X will push it higher")
                    human_pause(0.3, 0.6)
                break
            except Exception:
                continue
    except Exception as e:
        pass   # non-critical, never block the posting flow


def run_phase1_timeline_engagement(page, duration_mins: int = TIMELINE_WARMUP_MINUTES) -> dict:
    """
    Phase 1: Engage on timeline (mostly likes) to warm up the X algorithm.
    FIXED: Breaks out immediately if browser/page dies — no infinite loop.
    """
    print(f"\n{'='*65}")
    print(f" PHASE 1: TIMELINE WARMUP ({duration_mins} min — mostly likes)")
    print(f" → Likes on home feed (main action)")
    print(f" → Replies disabled; original posts remain in Phase 2")
    print(f"{'='*65}")

    warmup_end = time.time() + (duration_mins * 60)
    total_likes = 0
    total_replies = 0
    total_reposts = 0
    session_replied: set  = set()
    session_reposted: set = set()
    cycle = 0

    while time.time() < warmup_end:
        # ── CRITICAL FIX: bail out if browser died ──────────────────
        if not _is_page_alive(page):
            print("[Phase1] Browser closed — exiting warmup early.")
            break

        remaining_mins = (warmup_end - time.time()) / 60
        cycle += 1
        print(f"\n[Phase1] Pass #{cycle} | {remaining_mins:.1f} min remaining...")

        try:
            page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=15000)
            time.sleep(random.uniform(1.0, 2.0))
        except Exception as nav_err:
            print(f"[Phase1] Nav error: {nav_err} — exiting warmup.")
            break

        try:
            tweets = page.locator("article[data-testid='tweet']").all()
        except Exception:
            print("[Phase1] Can't read feed — browser likely closed. Exiting warmup.")
            break

        cycle_likes   = 0
        cycle_replies = 0
        cycle_reposts = 0

        for tweet in tweets[:20]:
            if time.time() >= warmup_end:
                break
            if not _is_page_alive(page):
                break
            try:
                link = tweet.locator("a[href*='/status/']").first
                href = link.get_attribute("href") or ""
                m = re.search(r"/status/(\d+)", href)
                if not m:
                    continue
                tid = m.group(1)

                # Skip promoted
                try:
                    if "promoted" in tweet.inner_text().lower():
                        continue
                except Exception:
                    pass

                text_el = tweet.locator("div[data-testid='tweetText']").first
                post_text = text_el.inner_text().strip() if text_el.count() else ""
                if not post_text or len(post_text) < 10:
                    continue

                lang = detect_language(post_text)

                # ACTION 1: LIKE (main action)
                try:
                    like_btn = tweet.locator("button[data-testid='like']").first
                    if like_btn.count() and like_btn.is_visible():
                        like_btn.click(timeout=2000)
                        cycle_likes += 1
                        human_pause(0.3, 0.6)
                except Exception:
                    pass

                # ACTION 2: 1 reply per pass max — just to look human
                if config.ENABLE_REPLIES and tid not in session_replied and cycle_replies < 1:
                    try:
                        reply_text = _generate_timeline_reply(post_text, lang)
                        if reply_text:
                            reply_btn = tweet.locator("[data-testid='reply']").first
                            if reply_btn.count() and reply_btn.is_visible():
                                try:
                                    tweet.scroll_into_view_if_needed(timeout=2000)
                                except Exception:
                                    pass
                                safe_click(reply_btn, page, timeout_ms=3000)
                                human_pause(0.8, 1.5)
                                textarea = wait_for_compose_box(page, timeout_ms=8000)
                                human_type(textarea, reply_text)
                                human_pause(0.8, 1.5)
                                submit = wait_for_submit_button(page, is_reply=True, timeout_ms=6000)
                                if submit and submit.is_visible():
                                    safe_click(submit, page, timeout_ms=4000)
                                    session_replied.add(tid)
                                    cycle_replies += 1
                                    print(f"[Phase1] ✓ Reply [{lang.upper()}]: {reply_text[:60]}")
                                    human_pause(1.0, 2.0)
                    except Exception:
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass

                # ACTION 3: Occasional repost (1 max per pass)
                if tid not in session_reposted and cycle_reposts < 1 and random.random() < 0.15:
                    try:
                        rt_btn = tweet.locator("button[data-testid='retweet']").first
                        if rt_btn.count() and rt_btn.is_visible():
                            safe_click(rt_btn, page, timeout_ms=3000)
                            human_pause(0.5, 1.0)
                            confirm = page.locator("div[data-testid='retweetConfirm']").first
                            if confirm.count() and confirm.is_visible():
                                safe_click(confirm, page, timeout_ms=3000)
                                session_reposted.add(tid)
                                cycle_reposts += 1
                                human_pause(0.8, 1.5)
                    except Exception:
                        pass

                human_pause(0.2, 0.5)

            except Exception:
                continue

        total_likes   += cycle_likes
        total_replies += cycle_replies
        total_reposts += cycle_reposts
        print(
            f"[Phase1] Pass #{cycle}: "
            f"+{cycle_likes} likes | +{cycle_replies} replies | +{cycle_reposts} reposts"
        )

        # Scroll and wait before next pass
        try:
            human_scroll(page, times=2)
        except Exception:
            pass
        time.sleep(random.uniform(3, 6))

    print(f"\n[Phase1] ✅ Done! {total_likes} likes | {total_replies} replies | {total_reposts} reposts")
    return {"likes": total_likes, "replies": total_replies, "reposts": total_reposts}


# ============================================================
# PHASE 2 — ORIGINAL TWEET BURST (50-60 tweets)
# ============================================================

def run_phase2_tweet_burst(page, num_posts: int = POSTS_PER_BURST,
                            fast_mode: bool = False, dry_run: bool = False) -> int:
    """
    Phase 2: Post 80 original tweets — text only, shitposts + facts + motivation mix.
    Increase the delay between original posts in 10-post tiers.
    """
    global _posts_published
    posts_done = 0
    errors = 0

    print(f"\n{'='*65}")
    print(f" PHASE 2: ORIGINAL TWEET BURST — {num_posts} TWEETS (text only)")
    print(" Gap: 30s initially, increasing by 30s every 10 successful posts")
    print(f" Mix: 50% shitpost | 25% facts | 25% motivation")
    print(f" Est. verified impr: ~{num_posts * 4000:,} – {num_posts * 6000:,}")
    print(f"{'='*65}")

    for i in range(num_posts):
        # Bail if browser died
        if not _is_page_alive(page):
            print("[Phase2] Browser closed — stopping burst.")
            break

        tweet_text = _generate_original_post()
        print(f"\n[Phase2] [{i+1}/{num_posts}] \"{tweet_text[:90]}...\"")

        if dry_run:
            print(f"[Phase2] [DRY-RUN] Would post: {tweet_text}")
            posts_done += 1
            continue

        # Text-only post
        ok = _submit_original_post(page, tweet_text, image_path=None)
        if ok:
            _save_post(tweet_text, had_image=False)
            posts_done += 1
            _posts_published += 1
            errors = 0
            stats = _get_today_stats()
            print(
                f"[Phase2] ✅ Post #{posts_done} done | "
                f"Est. verified impr today: {stats.get('est_verified_impr', 0):,}"
            )
            # ── ENGAGEMENT VELOCITY BOOST ───────────────────────────────
            # Immediately like own tweet → signals activity to X algo →
            # X pushes post higher in followers' For You + Following feeds
            _boost_post_velocity(page, tweet_text[:40])
        else:
            errors += 1
            print(f"[Phase2] ✗ Post failed (errors={errors})")
            if errors >= 5:
                print("[Phase2] Too many consecutive errors — stopping burst.")
                break

        if i < num_posts - 1:
            gap = gap_after_post(_posts_published)
            next_post_time = datetime.datetime.now() + datetime.timedelta(seconds=gap)
            print(f"[Phase2] ⏳ Next post at {next_post_time.strftime('%H:%M:%S')} ({gap:.0f}s)")
            time.sleep(gap)

    print(f"\n[Phase2] ✅ Burst complete: {posts_done}/{num_posts} tweets posted")
    return posts_done


# ============================================================
# PHASE 3 — QT ENGAGEMENT
# ============================================================

def run_phase3_qt(page, max_qts: int = QTS_PER_CYCLE, dry_run: bool = False) -> dict:
    """
    Phase 3: Quote Tweet mega-verified accounts.
    - Each QT counts as ORIGINAL CONTENT for verified impressions
    - QTs on @elonmusk/@sama etc. reach 60-80% verified audiences
    - Each QT: 5,000–50,000 verified impressions
    """
    print(f"\n{'='*65}")
    print(f" PHASE 3: QUOTE TWEET")
    print(f" QTs: {max_qts}")
    print(f" Each QT on mega-account = 5K–50K verified impressions")
    print(f"{'='*65}")

    qts_done = 0

    # --- Quote Tweet Mega Verified Accounts ---
    print(f"\n[Phase3] === QT SNIPER: Targeting {max_qts} mega-verified accounts ===")
    tech_targets = [
        target for target in QT_MEGA_TARGETS
        if re.search(r"\b(ai|tech|engineering|developer|dev)\b", target["cat"], re.I)
    ]
    shuffled = sorted(tech_targets, key=lambda x: -x["tier"])
    random.shuffle(shuffled[:10])   # randomize top-tier picks

    for target in shuffled:
        if qts_done >= max_qts:
            break

        handle = target["handle"]
        category = target["cat"]

        try:
            page.goto(f"https://x.com/{handle}", wait_until="domcontentloaded", timeout=25000)
            time.sleep(random.uniform(2.0, 3.5))
        except Exception as exc:
            print(f"[Phase3] Could not open @{handle}: {exc}")
            continue

        try:
            page.wait_for_selector("article[data-testid='tweet']", timeout=7000)
        except Exception:
            print(f"[Phase3] No tweets loaded for @{handle}")
            continue

        tweets = page.locator("article[data-testid='tweet']").all()[:5]

        for tweet_el in tweets:
            if qts_done >= max_qts:
                break
            try:
                link_el = tweet_el.locator("a[href*='/status/']").first
                if not link_el or link_el.count() == 0:
                    continue
                href = link_el.get_attribute("href", timeout=1200) or ""
                m = re.search(r"/([^/]+)/status/(\d+)", href)
                if not m:
                    continue
                author = m.group(1).lstrip("@")
                tid = m.group(2)

                if state_store.seen("agent17_qt_ids", tid):
                    continue

                text_el = tweet_el.locator("[data-testid='tweetText']").first
                if not text_el or text_el.count() == 0:
                    continue
                tweet_text = (text_el.inner_text(timeout=1200) or "").strip()
                if len(tweet_text) < 20:
                    continue

                qt_text = _generate_qt_hook(tweet_text, author, category)
                if not qt_text:
                    continue
                print(f"[Phase3] 🔁 QT @{author}: \"{qt_text[:60]}...\"")

                if dry_run:
                    state_store.mark("agent17_qt_ids", tid)
                    _save_qt(tid, author, qt_text)
                    qts_done += 1
                    print(f"[Phase3] [DRY-RUN] Would QT @{author}")
                    gap = random.randint(60, 120)
                    print(f"[Phase3] ⏳ Next QT in {gap}s")
                    time.sleep(gap)
                    continue

                retweet_btn = tweet_el.locator("button[data-testid='retweet']").first
                if not retweet_btn or not retweet_btn.count():
                    retweet_btn = tweet_el.locator("button[data-testid='unretweet']").first
                if not retweet_btn or not retweet_btn.count():
                    continue

                retweet_btn.scroll_into_view_if_needed(timeout=5000)
                safe_click(retweet_btn, page, timeout_ms=4000)
                human_pause(1.0, 1.5)

                quote_item = page.locator(
                    "[role='menuitem']:has-text('Quote'), a[href*='/compose/post']"
                ).first
                if quote_item and quote_item.count() > 0:
                    safe_click(quote_item, page, timeout_ms=4000)
                    human_pause(1.0, 1.5)
                else:
                    try:
                        page.keyboard.press("Escape")
                    except Exception:
                        pass
                    continue

                box = wait_for_compose_box(page, timeout_ms=10000)
                if not box:
                    try:
                        page.keyboard.press("Escape")
                    except Exception:
                        pass
                    continue

                human_type(box, qt_text)
                human_pause(1.5, 2.5)

                submit = wait_for_submit_button(page, is_reply=False, timeout_ms=10000)
                if not submit:
                    try:
                        page.keyboard.press("Escape")
                    except Exception:
                        pass
                    continue

                safe_click(submit, page, timeout_ms=5000)
                state_store.mark("agent17_qt_ids", tid)
                _save_qt(tid, author, qt_text)
                qts_done += 1

                stats = _get_today_stats()
                print(
                    f"[Phase3] ✅ QT #{qts_done} posted! @{author} | "
                    f"Est. verified impr today: {stats.get('est_verified_impr', 0):,}"
                )
                gap = random.randint(60, 120)
                print(f"[Phase3] ⏳ Next QT in {gap}s")
                time.sleep(gap)

            except Exception as e:
                print(f"[Phase3] QT error for @{handle}: {e}")
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                continue

    print(f"\n[Phase3] ✅ QTs done: {qts_done}")
    return {"qts": qts_done}


# ============================================================
# PROGRESS DASHBOARD
# ============================================================

def render_progress_bar(current: int, target: int = TARGET_VERIFIED_IMPRESSIONS,
                         width: int = 35) -> str:
    pct = min(100.0, (current / target) * 100) if target > 0 else 0
    filled = int(width * (pct / 100))
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}] {current:,}/{target:,} ({pct:.1f}%)"


def print_dashboard(label: str = ""):
    stats = _get_today_stats()
    today = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    title_suffix = f" — {label}" if label else ""

    print("\n" + "=" * 68)
    print(f" 📊 AGENT 17 — VERIFIED IMPRESSIONS SPRINT ({today}){title_suffix}")
    print("=" * 68)
    print(f"  ✅ COUNTS: Original Posts + Quote Tweets")
    print(f"  ❌ SKIPPED: Replies (don't count — Phase 1 replies = algo warmup only)")
    print(f"  Original Posts Today    : {stats.get('posts', 0):,}")
    print(f"  Quote Tweets Today      : {stats.get('qts', 0):,}")
    print(f"  Est. Verified Impr.     : {stats.get('est_verified_impr', 0):,}")
    print(f"  Progress                : {render_progress_bar(stats.get('est_verified_impr', 0))}")
    print("=" * 68 + "\n")


# ============================================================
# FULL CYCLE RUNNER
# ============================================================

def _kill_stale_browser_locks():
    """Clear stale Chromium locks from interrupted previous runs."""
    import glob
    lock_patterns = [
        os.path.join(PROFILE_DIR, "**", "SingletonLock"),
        os.path.join(PROFILE_DIR, "**", "SingletonCookie"),
        os.path.join(PROFILE_DIR, "SingletonLock"),
        os.path.join(PROFILE_DIR, "SingletonCookie"),
    ]
    removed = 0
    for pattern in lock_patterns:
        for lock_file in glob.glob(pattern, recursive=True):
            try:
                os.remove(lock_file)
                removed += 1
            except Exception:
                pass
    if removed:
        print(f"[agent17] Cleared {removed} stale browser lock(s).")


def run_full_cycle(fast_mode: bool = False, dry_run: bool = False,
                   skip_phase1: bool = False, skip_phase2: bool = False,
                   skip_phase3: bool = False):
    """
    Full cycle — reordered for MAXIMUM verified impressions:

      PHASE 3 FIRST: QT sniper (25 QTs on mega accounts = instant 125K–500K verified impr)
      PHASE 1:       5-min timeline warmup (mostly likes, 1 reply max)
      PHASE 2:       paced tweet burst (gap increases by 30s every 10 successful posts)

    QTs run FIRST because each QT on @elonmusk/@sama reaches their entire
    verified audience immediately — no need to wait for followers to see your posts.
    """
    cycle_start = time.time()
    print("\n" + "=" * 68)
    print(" AGENT 17 — PACED VERIFIED IMPRESSIONS CYCLE")
    print(" ORDER: QT Sniper → Warmup → Tweet Burst")
    print(f" Posts: {POSTS_PER_BURST} | QTs: {QTS_PER_CYCLE}")
    print(" Gap: 30s initially, increasing by 30s every 10 successful posts | QTs: 60-120s")
    print("=" * 68)

    print_dashboard("CYCLE START")

    try:
        with Browser(profile_dir=PROFILE_DIR) as browser:
            page = browser.page

            try:
                page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
                time.sleep(2.5)
            except Exception as e:
                print(f"[agent17] Navigation failed: {e}")
                return

            # ── PHASE 3 FIRST — QT sniper ──────────────
            # QTs run first because they reach mega verified audiences immediately
            if not skip_phase3:
                print("\n[agent17] 🚀 Starting Phase 3 FIRST (QTs = highest value action)")
                p3 = run_phase3_qt(page, dry_run=dry_run)
                print(
                    f"\n[agent17] Phase 3 done: "
                    f"{p3['qts']} QTs"
                )
                print_dashboard("After Phase 3 (QT)")

            # ── PHASE 1 — Brief warmup (mostly likes) ────────────────────
            if not skip_phase1:
                run_phase1_timeline_engagement(page, duration_mins=TIMELINE_WARMUP_MINUTES)

            # ── PHASE 2 — 80 tweet burst ─────────────────────────────────
            if not skip_phase2:
                posts = run_phase2_tweet_burst(
                    page,
                    num_posts=POSTS_PER_BURST,
                    fast_mode=fast_mode,
                    dry_run=dry_run,
                )
                print(f"\n[agent17] Phase 2 done: {posts} posts")
                print_dashboard("After Phase 2 (Posts)")

    except (Exception, KeyboardInterrupt) as e:
        if isinstance(e, KeyboardInterrupt):
            raise
        import traceback
        err_str = str(e).lower()
        if "closed pipe" in err_str or "i/o operation" in err_str:
            print("[agent17] Browser pipe closed (will retry)...")
        elif "browser has been closed" in err_str or "target closed" in err_str:
            print("[agent17] Browser closed unexpectedly:")
            traceback.print_exc()
        else:
            print(f"[agent17] Browser session error: {e}")
            traceback.print_exc()

    elapsed = time.time() - cycle_start
    print(f"\n[agent17] Cycle complete in {elapsed/60:.1f} min")
    print_dashboard("CYCLE DONE")


def _enable_windows_keepalive():
    """Prevent Windows from sleeping during non-stop agent run."""
    if sys.platform != "win32":
        return
    import ctypes
    ES_CONTINUOUS        = 0x80000000
    ES_SYSTEM_REQUIRED   = 0x00000001
    ES_DISPLAY_REQUIRED  = 0x00000002
    ES_AWAYMODE_REQUIRED = 0x00000040
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED | ES_DISPLAY_REQUIRED
        )
        print("[agent17] 🛡️  Windows Sleep Guard ACTIVE — lid-close & idle sleep prevented")
    except Exception as exc:
        print(f"[agent17] Warning: could not set sleep guard: {exc}")
    # Also set lid-close to 'Do Nothing' via powercfg
    try:
        import subprocess
        for flag in ["/SETACVALUEINDEX", "/SETDCVALUEINDEX"]:
            subprocess.run(
                ["powercfg", flag, "SCHEME_CURRENT",
                 "4f971e89-eebd-4455-a8de-9e59040e7347",
                 "5ca83367-6e45-459f-a27b-476b1d01c936", "000"],
                capture_output=True, check=False
            )
        subprocess.run(["powercfg", "/SETACTIVE", "SCHEME_CURRENT"],
                       capture_output=True, check=False)
    except Exception:
        pass


def run_keepalive_loop(fast_mode: bool = False, dry_run: bool = False):
    """Non-stop infinite loop — all 3 phases, no sleep, crash-safe.

    With X Premium Ultra:
      - 120 posts/cycle  ×  5K-6K verified impr/post  = 600K–720K impr/cycle
      - 40 QTs/cycle     ×  8K avg verified impr/QT   = 320K impr/cycle
      - Combined daily potential: 1M+ verified impressions
    """
    _enable_windows_keepalive()

    print("=" * 68)
    print("  AGENT 17: ULTRA KEEPALIVE — NON-STOP VERIFIED IMPRESSIONS")
    print(f"  Mode    : X Premium Ultra (priority reach + higher rate limits)")
    print(f"  Target  : {TARGET_VERIFIED_IMPRESSIONS:,}+ verified impressions/day")
    print(f"  Posts   : {POSTS_PER_BURST}/cycle | QTs: {QTS_PER_CYCLE}/cycle")
    print("  Gap     : 30s initially, increasing by 30s every 10 successful posts (QTs: 60-120s)")
    print(f"  Started : {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 68)

    cycle = 0
    total_posts_session = 0
    total_qts_session   = 0
    session_start       = time.time()
    consecutive_errors  = 0

    while True:
        # Re-assert sleep prevention every cycle
        _enable_windows_keepalive()

        stats = _get_today_stats()
        current_impr = stats.get("est_verified_impr", 0)

        if current_impr >= TARGET_VERIFIED_IMPRESSIONS:
            print("\n" + "★" * 68)
            print(f" 🏆 TARGET HIT: {current_impr:,} VERIFIED IMPRESSIONS TODAY!")
            print(f" 🚀 ULTRA MODE: Pushing for maximum earnings buffer...")
            print("★" * 68 + "\n")

        cycle += 1
        session_elapsed = time.time() - session_start
        posts_per_hr = (total_posts_session / (session_elapsed / 3600)) if session_elapsed > 0 else 0
        print(f"\n[agent17] ═══ ULTRA CYCLE #{cycle} "
              f"| Session: {session_elapsed/3600:.1f}h "
              f"| Posts: {total_posts_session} ({posts_per_hr:.0f}/hr) "
              f"| QTs: {total_qts_session} "
              f"| VHT Est: {current_impr:,} ═══")

        try:
            run_full_cycle(fast_mode=fast_mode, dry_run=dry_run)
            consecutive_errors = 0

            # Update session totals from today's stats
            new_stats = _get_today_stats()
            total_posts_session = new_stats.get("posts", 0)
            total_qts_session   = new_stats.get("qts", 0)

        except KeyboardInterrupt:
            raise
        except Exception as exc:
            consecutive_errors += 1
            print(f"[agent17] Cycle error #{consecutive_errors}: {exc}")
            if consecutive_errors >= 5:
                print("[agent17] 5 consecutive errors — sleeping 2 min before retry...")
                time.sleep(120)
                consecutive_errors = 0
            else:
                time.sleep(20)
            continue

        rest = random.randint(*CYCLE_REST_SECS)
        next_time = (datetime.datetime.now() + datetime.timedelta(seconds=rest)).strftime("%H:%M:%S")
        print(f"\n[agent17] Cycle #{cycle} done. Next cycle at {next_time} (rest: {rest}s)")
        time.sleep(rest)


# ============================================================
# CLI ENTRY POINT
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        prog="agent17",
        description="Agent 17 — Maximum Verified Impressions Machine (3-Phase: Warmup → Burst → QT)",
    )
    parser.add_argument("--post-math", action="store_true",
                        help="Post one relevant 10th-class maths question with an image")
    parser.add_argument("--fast",       action="store_true", help="No effect (post gaps increase every 10 successful posts)")
    parser.add_argument("--dry-run",    action="store_true", help="Simulate without posting")
    parser.add_argument("--stats",      action="store_true", help="Show today's dashboard and exit")
    parser.add_argument("--phase1",     action="store_true", help="Only run Phase 1 (timeline engagement)")
    parser.add_argument("--phase2",     action="store_true", help="Only run Phase 2 (tweet burst)")
    parser.add_argument("--phase3",     action="store_true", help="Only run Phase 3 (QT)")
    parser.add_argument("--keepalive",  action="store_true", help="Infinite loop — all 3 phases continuously")
    args = parser.parse_args()

    _kill_stale_browser_locks()
    _load_history()

    if args.stats:
        print_dashboard()
        return

    if args.post_math:
        try:
            with Browser(profile_dir=PROFILE_DIR) as browser:
                page = browser.page
                page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
                time.sleep(2.5)
                if run_single_math_post(page):
                    print("[agent17] ✅ Maths image post published")
                else:
                    print("[agent17] ✗ Maths image post failed")
        except KeyboardInterrupt:
            print("\n[agent17] Stopped by user.")
        except Exception as e:
            print(f"[agent17] Post failed: {e}")
        return

    # Phase-only modes
    if args.phase1 or args.phase2 or args.phase3:
        skip1 = not args.phase1
        skip2 = not args.phase2
        skip3 = not args.phase3
        # If only one phase flag is set, run just that phase
        # If multiple, run those phases
        if args.phase1 and not args.phase2 and not args.phase3:
            skip1 = False; skip2 = True; skip3 = True
        elif args.phase2 and not args.phase1 and not args.phase3:
            skip1 = True; skip2 = False; skip3 = True
        elif args.phase3 and not args.phase1 and not args.phase2:
            skip1 = True; skip2 = True; skip3 = False
        else:
            skip1 = not args.phase1
            skip2 = not args.phase2
            skip3 = not args.phase3
        try:
            run_full_cycle(
                fast_mode=args.fast,
                dry_run=args.dry_run,
                skip_phase1=skip1,
                skip_phase2=skip2,
                skip_phase3=skip3,
            )
        except KeyboardInterrupt:
            print("\n[agent17] Stopped by user.")
            print_dashboard()
        return

    if args.keepalive:
        try:
            run_keepalive_loop(fast_mode=args.fast, dry_run=args.dry_run)
        except KeyboardInterrupt:
            print("\n[agent17] Stopped by user.")
            print_dashboard()
        return

    # Default: one full cycle
    try:
        run_full_cycle(fast_mode=args.fast, dry_run=args.dry_run)
    except KeyboardInterrupt:
        print("\n[agent17] Stopped by user.")
        print_dashboard()
    except ValueError as e:
        if "closed pipe" in str(e).lower():
            print("\n[agent17] Browser pipe closed — was a previous run interrupted?")
            print("[agent17] Restarting cleanly...")
            time.sleep(3)
            try:
                run_full_cycle(fast_mode=args.fast, dry_run=args.dry_run)
            except KeyboardInterrupt:
                print("\n[agent17] Stopped by user.")
                print_dashboard()
        else:
            raise


if __name__ == "__main__":
    main()
