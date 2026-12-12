# -*- coding: utf-8 -*-
"""
agent22_bangalore_intern.py
===========================
Persona account: a 21-year-old Indian intern in Bangalore, figuring out life.

Daily rhythm (IST, machine clock) - photo posts, see SLOT_SPECS for windows / odds:
  gm (nature/flower) -> morning jog -> morning chai -> breakfast -> commute* -> desk*
  -> lunch -> evening chai -> good evening (sky) -> dinner -> goodnight
  weekends: a weekend-life moment (gully cricket, laundry, sabzi market...) and
  once a week a Bangalore outing.                                   (* weekdays)
  Everything in between: text-only shitposts (persona voice).

Posting-only mode: no replies, likes, follows, or quote engagement between posts.

Run:
  python agent22_bangalore_intern.py             # run forever
  python agent22_bangalore_intern.py --dry-run   # generate + print, never touch X
  python agent22_bangalore_intern.py --once      # one post + one engagement round, then exit

Settings (env):
  A22_POSTS_PER_HOUR    default 30
  A22_REPLIES_PER_HOUR  used only when config.ENABLE_REPLIES is enabled
  A22_REPLY_GAP_MIN/MAX default 0/0   (seconds to wait between replies)
  A22_FOLLOWS_PER_DAY   default 120   (X hard-limits ~400/day; stay well under)
  A22_ACTIVE_START      default 0     (hour, 24h; 0 + 24 = non-stop)
  A22_ACTIVE_END        default 24    (hour; may wrap past midnight)
  PEXELS_API_KEY        optional - real stock photos; otherwise free AI photos (Pollinations)
"""

from __future__ import annotations

import sys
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

import argparse
import json
import os
import random
import re
import time
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

import requests
from PIL import Image

import config
import llm_router
import pexels_media
from posting_schedule import gap_after_post
from browser_utils import (Browser, compose_dialog_open, discard_compose, find_post_button, human_pause,
                           human_scroll, human_type, open_new_post_compose, safe_click, wait_for_compose_box)
from login_check import ensure_logged_in
import agent18_homefeed_verified_blaster as a18


# ============================================================
# SETTINGS
# ============================================================

POSTS_PER_HOUR = float(os.getenv("A22_POSTS_PER_HOUR", "30"))
POST_MIN_GAP_SECONDS = float(os.getenv("A22_POST_MIN_GAP_SECONDS", "45"))
REPLIES_PER_HOUR = float(os.getenv("A22_REPLIES_PER_HOUR", "0"))     # 0 = no cap, reply non-stop between posts
REPLY_GAP = (float(os.getenv("A22_REPLY_GAP_MIN", "0")), float(os.getenv("A22_REPLY_GAP_MAX", "0")))  # seconds between replies
FOLLOWS_PER_DAY = int(os.getenv("A22_FOLLOWS_PER_DAY", "120"))
ENGAGE_MODE = os.getenv("A22_ENGAGE_MODE", "reply").lower()          # "reply" (home feed) | "quote" (viral posts)
QUOTES_PER_HOUR = float(os.getenv("A22_QUOTES_PER_HOUR", "10"))
MEDIA_MIN_GAP_MIN = float(os.getenv("A22_MEDIA_MIN_GAP_MIN", "30"))  # min minutes between photo/video stories
MEDIA_COOLDOWN = float(os.getenv("A22_MEDIA_COOLDOWN", "1.6"))        # next cycle is this much longer after a media post
VIDEO_SHARE = float(os.getenv("A22_VIDEO_SHARE", "0.3"))              # share of media posts that use a video clip
ACTIVE_START = int(os.getenv("A22_ACTIVE_START", "0"))
ACTIVE_END = int(os.getenv("A22_ACTIVE_END", "24"))   # 0-24 = run 24/7
POSTS_PER_BROWSER_SESSION = 30
POST_MAX_CHARS = 270

HISTORY_FILE = Path("agent22_history.json")
STATE_FILE = Path("agent22_state.json")
FOLLOWED_FILE = Path("agent22_followed.json")
TWEET_LOG_FILE = Path("posted_tweets.txt")      # shared across agents -> no cross-agent repeats
MEDIA_DIR = Path("generated_media") / "agent22"
MEDIA_DIR.mkdir(parents=True, exist_ok=True)
LOCK_FILE = Path(".agent22.lock")
LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)

DRY_RUN = False
_posts_published = 0


def log(msg: str):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] [a22] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_DIR / "agent22.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ============================================================
# LOCK (one copy only)
# ============================================================

def _pid_alive(pid: int) -> bool:
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, timeout=10)
        return str(pid) in out.stdout
    except Exception:
        return False


def acquire_lock() -> bool:
    if LOCK_FILE.exists():
        try:
            pid = int(LOCK_FILE.read_text().strip() or 0)
            if pid and pid != os.getpid() and _pid_alive(pid):
                return False
        except Exception:
            pass
    LOCK_FILE.write_text(str(os.getpid()))
    return True


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, data):
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        log(f"could not save {path}: {e}")


# ============================================================
# PERSONA + CONTENT
# ============================================================

PERSONA = (
    "You write tweets as a 21-year-old Indian guy doing his first internship at a tech startup in Bangalore. "
    "Every post must focus on artificial intelligence, quantum computing, or technology: practical AI tools, "
    "software engineering, quantum research, hardware, cybersecurity, robotics, or a verified current tech "
    "development. Use Bangalore or internship details only when they naturally support the tech topic. "
    "He is warm, self-aware and direct. Keep claims accurate; never invent news, research, or benchmarks. "
    "Writing rules: sound like a real person, not a brand. Mostly lowercase. Simple everyday English "
    "(sometimes natural Hinglish). Short. No hashtags in generated text; the publisher adds relevant ones. "
    "No links. No @mentions. Never mention being an AI. "
    "Never use the words 'journey', 'grind', 'hustle culture', 'vibes check', 'delve'. "
    "Never state the exact clock time or date in the tweet. "
    "Avoid politics, religious opinions or debates (a simple personal temple visit is fine), marriage, "
    "babies and anything offensive. When writing about poor or struggling people, be kind and respectful, "
    "never mock them and never make him sound like a hero."
)

# One day in his life, in time order. days: "all" | "weekday" | "weekend".
# chance: probability the moment happens on a given day, so days don't all look identical.
SPEC_VERSION = 2
SLOT_SPECS = {
    "gm": {
        "window": ((6, 0), (6, 50)), "days": "all", "chance": 1.0,
        "brief": "a 'good morning X' tweet: greet X (say gm or good morning), add one genuinely positive, "
                 "specific thought for the day from his life. 1-2 short lines. One emoji like a sun or flower is ok.",
        "photo": "a fresh morning nature shot: flowers, dew on leaves, a plant on the balcony, morning sun "
                 "through trees, a bloom on the street - pick ONE that fits the tweet",
    },
    "jog": {
        "window": ((6, 40), (7, 30)), "days": "all", "chance": 0.75,
        "brief": "a morning jog / walk tweet: he dragged himself out for a run in the nearby park or around the "
                 "lake, uncles doing laughing yoga, dogs chasing, running shoes, breathless, small win. Funny or proud.",
        "photo": "an early morning jogging track in an Indian park or around a lake, trees, soft sunlight, "
                 "or running shoes on the track",
    },
    "chai": {
        "window": ((7, 25), (8, 10)), "days": "all", "chance": 0.9,
        "brief": "a morning chai tweet: his first cup of chai (adrak / elaichi chai in a steel glass or "
                 "kulhad, or the tapri near the flat), sitting on the balcony, chai over coffee loyalty. Warm and funny.",
        "photo": "a glass or kulhad of Indian masala chai in morning light, on a balcony ledge or at a tea stall",
    },
    "breakfast": {
        "window": ((8, 15), (9, 10)), "days": "all", "chance": 0.85,
        "brief": "a breakfast tweet: what he is eating this morning (idli vada, masala dosa at the darshini, "
                 "poha, upma, bread omelette, aloo paratha he misses from home, maggi when late) with a funny "
                 "or honest one-liner.",
        "photo": "his breakfast plate exactly as described in the tweet, shot from above on a simple table",
    },
    "commute": {
        "window": ((9, 15), (10, 20)), "days": "weekday", "chance": 0.9,
        "brief": "a commute tweet: on the BMTC bus / namma metro / auto / rapido bike taxi to office, "
                 "Bangalore traffic, window seat thoughts, earphones, rain or sun. Relatable and funny.",
        "photo": "a view from his commute matching the tweet: inside a city bus, metro coach, traffic seen "
                 "from a bus window, or an auto ride, Bangalore street",
    },
    "desk": {
        "window": ((10, 30), (11, 50)), "days": "weekday", "chance": 0.9,
        "brief": "a work-desk tweet: he just reached his desk, laptop open, a task/standup/bug/deadline, "
                 "what he is learning as an intern. Honest and funny.",
        "photo": "his office desk: an open laptop with code or a dashboard, a coffee cup, maybe notebook and "
                 "headphones, modern startup office",
    },
    "lunch": {
        "window": ((13, 0), (14, 15)), "days": "all", "chance": 0.75,
        "brief": "a lunch tweet: office cafeteria meals, a south indian thali / meals on banana leaf, "
                 "rajma chawal he misses from home, sharing tiffin with colleagues, post-lunch sleepiness.",
        "photo": "an Indian lunch plate or thali as described in the tweet, simple table or banana leaf",
    },
    "evening_chai": {
        "window": ((16, 30), (17, 25)), "days": "all", "chance": 0.7,
        "brief": "an evening chai break tweet: chai + samosa / bajji / Parle-G / Marie biscuit, the 5pm "
                 "tapri gang from office, gossip and existential questions over chai. Funny and warm.",
        "photo": "evening chai with samosa or biscuits at an Indian roadside tea stall or office pantry",
    },
    "evening": {
        "window": ((18, 0), (19, 15)), "days": "all", "chance": 1.0,
        "brief": "a 'good evening' tweet: greet X with good evening, the evening sky, a small reflection on "
                 "the day or a positive note. 1-2 short lines.",
        "photo": "the evening sky in the city: sunset clouds, orange/pink sky over buildings or trees, seen "
                 "from a terrace or street",
    },
    "weekend_life": {
        "window": ((15, 0), (17, 30)), "days": "weekend", "chance": 0.75,
        "brief": "a weekend life tweet - pick ONE: gully cricket with roommates and the neighbour kids, "
                 "doing a week of laundry, buying vegetables at the local market and getting fooled on price, "
                 "trying to cook rajma for the first time, cleaning the flat, a haircut at the local salon. "
                 "Funny and real.",
        "photo": "a photo matching the weekend activity in the tweet: gully cricket bat and ball on a street, "
                 "clothes drying on a balcony, an Indian vegetable market, a pot of home cooked food",
    },
    "dinner": {
        "window": ((20, 30), (21, 45)), "days": "all", "chance": 0.7,
        "brief": "a dinner tweet: dal chawal he cooked himself, swiggy order after a long day, late night "
                 "maggi, eating with roommates while watching cricket, mom on video call asking 'khana khaya?'.",
        "photo": "a simple Indian dinner as described in the tweet: dal rice, maggi bowl, rotis, or a takeaway box",
    },
    "gn": {
        "window": ((22, 45), (23, 40)), "days": "all", "chance": 0.6,
        "brief": "a goodnight X tweet: winding down, one honest thought about the day or about figuring out "
                 "life at 21, maybe after calling home. Soft, positive, 1-2 lines.",
        "photo": "a calm night scene: the moon over city rooftops, a cosy bedside lamp, or the city lights "
                 "from a balcony",
    },
}

OUTING_SPEC = {
    "window": ((11, 0), (17, 0)),
    "brief": "a weekend outing tweet: he visited ONE Bangalore spot today (pick: {place}). Say where he is "
             "and one honest, warm or funny line about it.",
    "photo": "a photo of {place} in Bangalore as a visitor would take it on a phone",
}

# Small "this happened today" life stories, posted WITH a photo in between the
# text shitposts. hours = (start, end) when the story is plausible; each story
# is used at most once a day.
STORY_SHARE = float(os.getenv("A22_STORY_SHARE", "0.35"))   # share of non-slot posts that are stories
STORY_MOMENTS = {
    "temple": ((6, 10), "he visited the small temple near his flat before work / in the evening: the bell, "
                        "prasad, worrying about his slippers outside, feeling calm or thinking of home",
               "a small south indian temple entrance with flowers, diyas or a temple bell, no faces"),
    "temple_eve": ((17, 21), "an evening temple visit with a roommate: diyas, the aarti sound, prasad, a "
                             "quiet moment, mom being happy when he told her",
                   "an indian temple at dusk with oil lamps glowing, no faces"),
    "beggar_food": ((11, 21), "an old man asking for money at the signal / outside the metro; he bought him "
                              "food or shared his parcel and they talked for two minutes. Simple and humble",
                    "a simple food parcel or a plate of food on a street corner in india, no faces"),
    "beggar_chai": ((7, 20), "an old amma sitting near the bus stop who asked for help; he got her chai and "
                             "biscuits and she blessed him. Small, warm, real",
                    "a glass of chai and a packet of biscuits on a street ledge in india, no faces"),
    "street_dog": ((7, 23), "the street dog near his PG that now waits for him every day; he feeds it "
                            "Parle-G / leftover roti, he has secretly named it",
                   "a friendly indian street dog sitting on a quiet street"),
    "auto_uncle": ((9, 22), "a conversation with an auto driver uncle on the ride: his kids, his advice, "
                            "something unexpectedly wise or funny he said",
                   "inside an indian auto rickshaw looking at the road ahead"),
    "flower_amma": ((8, 19), "an old amma selling jasmine / marigold flowers on the footpath; he bought some "
                             "without bargaining and she smiled. Thought of his mom",
                    "jasmine and marigold flower strings on a basket at an indian street stall, no faces"),
    "cobbler": ((10, 19), "his chappal / shoe broke on the road and a roadside cobbler fixed it for "
                          "20 rupees in 5 minutes while telling him life stories",
                "a roadside cobbler's tools and an old shoe being repaired, india, close up"),
    "rain_busstop": ((14, 20), "sudden Bangalore rain drenched him; he waited at a bus stop with strangers, "
                               "someone shared an umbrella or a joke",
                     "heavy rain at an indian bus stop, wet road, evening"),
    "lost_aunty": ((9, 20), "an aunty was lost and asked him for directions; he helped her in broken "
                            "kannada + hindi + google maps and walked her there",
                   "a busy bangalore street corner with shops, daytime"),
    "delivery_guy": ((12, 23), "the delivery guy came in heavy traffic / rain; he gave him water and they "
                               "chatted a bit; the guy is also a student",
                     "a food delivery bag on a scooter parked on an indian street"),
    "watchman": ((7, 23), "the building watchman uncle: his small talk, his radio, he saved a parcel for "
                          "him, or shared his tea",
                 "a small watchman cabin at an indian apartment gate with a plastic chair"),
    "coconut": ((10, 18), "tender coconut on the roadside after a hot walk; the vendor slicing it in "
                          "seconds, the malai at the end",
                "a tender coconut with a straw at an indian roadside stall"),
    "bus_seat": ((8, 20), "he gave his bus seat to an elderly uncle / aunty who then talked to him the "
                          "whole ride or gave him a toffee",
                 "inside a crowded indian city bus, seats and windows, no faces"),
    "old_bookstore": ((11, 19), "found a tiny second-hand bookstore in an old lane; bought a book for "
                                "50 rupees; the old owner recommended something",
                      "stacks of old second-hand books in a small indian bookstore"),
    "mom_parcel": ((11, 20), "a courier parcel from mom arrived: homemade pickles / ladoos / snacks; the "
                             "roommates attacked it; he got emotional a little",
                   "jars of homemade indian pickle and a box of ladoos on a table"),
    "veg_vendor": ((7, 12), "bought vegetables from an old vendor on a cart and did not bargain this time; "
                            "she added an extra handful of coriander",
                  "a vegetable cart full of fresh indian vegetables on a street"),
    "kirana": ((8, 22), "the kirana shop uncle now remembers his usual order and asked why he looked "
                        "tired; small city kindness",
               "shelves of a small indian kirana grocery shop"),
    "terrace_powercut": ((19, 23), "power cut in the flat; everyone ended up on the terrace, stars, "
                                   "random deep talk with roommates",
                         "a night terrace view in an indian city with a few lights and a dark sky"),
    "lost_lane": ((10, 18), "took a wrong turn and found a beautiful old lane: an old house, a mural, a "
                            "tree full of flowers",
                  "an old colourful house in a quiet bangalore lane with a big tree"),
    "cooked_roommates": ((19, 22), "he cooked dinner for the roommates for the first time; half success, "
                                   "half disaster, everyone ate anyway",
                         "a big steel pot of home cooked indian food on a small kitchen stove"),
    "senior_meet": ((12, 22), "randomly met his college senior in a cafe / metro; they talked about "
                              "life, job, being confused at 21",
                    "two cups of filter coffee on a cafe table in bangalore"),
    "gurudwara_langar": ((12, 15), "went to the gurudwara with a punjabi colleague and ate langar sitting on "
                                   "the floor; everyone equal, best dal ever",
                         "steel plates of dal and roti at a gurudwara langar, no faces"),
    "temple_sunday": ((7, 12), "sunday morning visit to a big old temple with a roommate; the flower sellers "
                               "outside, the queue, the coconut, the peace inside",
                      "flower and coconut offerings outside a south indian temple, no faces"),
    "mandir_bells": ((18, 22), "walked past a small roadside shrine during evening aarti and stopped for a "
                               "minute; reminded him of his dadi",
                     "a small roadside shrine in india lit with diyas at night"),
    "chaiwala_kid": ((8, 20), "the young boy at the tea stall who works and studies; he showed him his "
                              "school notebook proudly",
                     "a roadside indian tea stall with steel kettle and glasses, no faces"),
    "security_guard": ((9, 21), "the office security guard bhaiya who greets everyone by name; today they "
                                "talked about his village and his daughter's exams",
                       "an office building entrance in bangalore with a security desk, no faces"),
    "pigeon_balcony": ((7, 18), "a pigeon built a nest on his balcony and now he can't use it, but he "
                                "secretly checks on the eggs every day",
                       "a pigeon nest with eggs on an indian apartment balcony"),
    "old_couple_park": ((6, 10), "an old couple walking hand in hand in the park every morning; today they "
                                 "smiled at him; thinking about life",
                        "an empty park bench under trees in morning light in india"),
    "train_home_call": ((19, 23), "video called his parents; dad pretended not to care, then asked three "
                                  "times when he is coming home",
                        "a phone on a bed showing a video call screen, cosy room lamp, no faces"),
    "tailor": ((11, 19), "got his pant altered at a tiny tailor shop; the tailor uncle has been sewing "
                         "for 40 years and gave unsolicited life advice",
               "an old sewing machine in a small indian tailor shop"),
    "street_food_bhaiya": ((17, 22), "the pani puri bhaiya gave him an extra puri because he is a regular now; "
                                     "feels like a local finally",
                           "a plate of pani puri at an indian street stall"),
    "bike_puncture": ((9, 20), "his friend's bike got a puncture; a random mechanic uncle fixed it and "
                               "refused extra money",
                      "a roadside puncture repair shop in india with tyres"),
    "library": ((10, 19), "spent the afternoon in the state central library in cubbon park; silence, "
                          "old books, felt like a student again",
                "tall wooden shelves of old books in a quiet library"),
    "festival_lights": ((18, 23), "the street near his flat is lit up for a festival; kids bursting crackers, "
                                  "aunties distributing sweets, he got some too",
                        "indian street decorated with festival lights and diyas at night"),
    "helped_roommate": ((20, 24), "stayed up helping his roommate prepare for an interview; mock questions, "
                                  "maggi, belief in each other",
                        "two laptops and two cups of chai on a bed late at night"),
    "plant_bought": ((9, 18), "bought his first plant from a roadside nursery; the nursery uncle explained "
                              "watering like a strict teacher",
                     "small potted plants at a roadside nursery in india"),
    "school_kids": ((7, 9), "saw kids running for the school bus with oversized bags; nostalgia hit hard",
                    "an indian school bus on a morning street"),
}

BANGALORE_PLACES = [
    "Cubbon Park", "Lalbagh Botanical Garden", "Nandi Hills at sunrise", "Church Street", "Ulsoor Lake",
    "Bangalore Palace", "Sankey Tank", "Commercial Street", "Indiranagar 12th Main cafes",
    "Vidhana Soudha", "Hebbal Lake", "Bannerghatta National Park", "Brigade Road", "Visvesvaraya Museum",
    "Turahalli Forest", "Malleshwaram 8th Cross", "Bugle Rock Park in Basavanagudi", "VV Puram food street",
    "Skandagiri hills trek", "Agara Lake", "ISKCON Temple Rajajinagar", "Koramangala cafe hopping",
]

SHITPOST_TOPICS = [
    *config.GROWTH_POST_TYPES,
]

SHITPOST_ANGLES = [
    "deadpan observation", "fake news headline about his own life", "petty complaint",
    "absurd comparison", "tiny win treated like a huge win", "brutally honest confession",
    "sudden twist at the end", "overthinking a small thing", "'nobody:' style setup",
    "self-roast", "wholesome but funny", "conversation snippet (me: / him:) in max 3 lines",
]


def _clean_tweet(text: str) -> str:
    text = (text or "").strip().strip('"').strip("'").strip()
    text = re.sub(r"#\w+", "", text)                   # no hashtags
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _day_context(hhmm: str | None = None) -> str:
    now = datetime.now()
    if hhmm:   # photo posts describe the scheduled moment, not whenever generation runs
        h, m = map(int, hhmm.split(":"))
        now = now.replace(hour=h, minute=m)
    return f"Today is {now.strftime('%A')}, {now.strftime('%d %B')}, time is {now.strftime('%I:%M %p')} in Bangalore."


# ============================================================
# DEDUP (never repeat a tweet - across ALL agents)
# ============================================================

_all_texts: set[str] = set()
_all_word_sets: list[set] = []


def _words(t: str) -> set:
    return set(re.sub(r"[^a-z0-9\s]", "", t.lower()).split())


def _load_dedup():
    if _all_texts:
        return
    texts = []
    if TWEET_LOG_FILE.exists():
        with open(TWEET_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith(("---", "#")):
                    continue
                if line.startswith("[") and "]" in line:
                    line = line.split("]", 1)[1].strip()
                texts.append(line)
    texts += [h.get("text", "") for h in _load_json(HISTORY_FILE, [])]
    for t in texts:
        if t:
            _all_texts.add(t.strip().lower())
    # word sets only for recent tweets (keeps it fast, old ones still exact/substring checked)
    _all_word_sets.extend(w for w in (_words(t) for t in texts[-6000:]) if len(w) >= 3)
    log(f"dedup loaded: {len(_all_texts)} past tweets")


def is_duplicate(text: str, threshold: float = 0.5) -> bool:
    _load_dedup()
    norm = text.strip().lower()
    if norm in _all_texts:
        return True
    if len(norm) > 25:
        for past in _all_texts:
            if len(past) > 25 and (norm in past or past in norm):
                return True
    cw = _words(norm)
    if len(cw) < 3:
        return False
    for hw in _all_word_sets:
        inter = len(cw & hw)
        if inter and inter / len(cw | hw) >= threshold:
            return True
    return False


def remember(text: str, kind: str, media: str | None):
    _all_texts.add(text.strip().lower())
    _all_word_sets.append(_words(text))
    if DRY_RUN:
        return
    hist = _load_json(HISTORY_FILE, [])
    hist.append({"ts": datetime.now().isoformat(timespec="seconds"), "kind": kind, "text": text, "media": media})
    _save_json(HISTORY_FILE, hist[-3000:])
    try:
        with open(TWEET_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}]  {text.replace(chr(10), ' / ')}\n")
    except Exception as e:
        log(f"could not write tweet log: {e}")


def _recent_texts(n: int = 15) -> str:
    hist = _load_json(HISTORY_FILE, [])[-n:]
    return " | ".join(h["text"][:80].replace("\n", " ") for h in hist) or "none"


# ============================================================
# GENERATION
# ============================================================

def _llm(system: str, user: str, max_tokens: int = 400, temperature: float = 1.0) -> str | None:
    try:
        return llm_router.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens, temperature=temperature,
        )
    except Exception as e:
        log(f"llm error: {e}")
        return None


def make_photo_post(kind: str, brief: str, photo_hint: str, story: bool = False) -> dict | None:
    """Caption + matching photo description, unique against history."""
    max_chars, length_rule = (260, "Tweet max 240 characters, 2-4 short lines, told like a tiny story "
                                   "that happened to him today (what happened, one detail, how he felt).") \
        if story else (220, "Tweet max 180 characters.")
    system = PERSONA + (
        " You are writing one tweet that will be posted WITH a photo. "
        "Return ONLY JSON: {\"tweet\": \"...\", \"photo_query\": \"3-5 word stock photo search (add 'india' "
        "for food/street/commute scenes; prefer scenes with no people's faces)\", "
        "\"photo_prompt\": \"one sentence describing the exact photo\"}. "
        f"The photo must match the tweet exactly. The caption must stay focused on AI, quantum computing, "
        f"or technology; use the brief only as a natural setting when it fits. {length_rule} "
        "The ideas in the brief are OPTIONS: pick exactly ONE small moment, never list several."
    )
    for attempt in range(4):
        user = (
            f"{_day_context(_slot_time(kind))}\nWrite about a useful AI, quantum computing, or technology "
            f"idea. Optional setting: {brief}\nPhoto idea: {photo_hint}.\n"
            f"Do not repeat or resemble these recent posts: {_recent_texts()}"
        )
        d = _extract_json(_llm(system, user, temperature=1.0) or "")
        if not d or not d.get("tweet"):
            continue
        tweet = _clean_tweet(d["tweet"])
        if not (10 < len(tweet) <= max_chars):   # long captions read like a list, not a person
            continue
        if re.search(r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s?(am|pm)\b|\bpreach", tweet, re.I):
            continue   # clock times / leaked instructions

        if is_duplicate(tweet):
            log(f"dedup: {kind} caption too similar, retrying")
            continue
        return {"kind": kind, "text": tweet,
                "photo_query": (d.get("photo_query") or photo_hint)[:80],
                "photo_prompt": d.get("photo_prompt") or photo_hint}
    return None


def make_shitpost() -> dict | None:
    for attempt in range(5):
        topic = random.choice(SHITPOST_TOPICS)
        angle = random.choice(SHITPOST_ANGLES)
        lang = "natural Hinglish (Hindi in English letters)" if random.random() < 0.2 else "simple English only, no Hindi"
        system = PERSONA + (
            " Write ONE text-only shitpost tweet. Output ONLY the tweet text, nothing else. "
            "Max 220 characters. It must be genuinely funny or relatable on first read."
        )
        user = (
            f"{_day_context()}\nTopic: {topic}\nStyle: {angle}\nLanguage: {lang}\n"
            f"Do not repeat the joke, structure or topic of these recent posts: {_recent_texts(25)}"
        )
        raw = _llm(system, user, max_tokens=300, temperature=1.05)
        if not raw:
            continue
        # keep short multi-line formats ("nobody:", "me: / him:") intact
        lines = [l.strip() for l in raw.strip().split("\n") if l.strip()][:4]
        tweet = _clean_tweet("\n".join(lines))
        if not (15 < len(tweet) <= POST_MAX_CHARS):
            continue
        if is_duplicate(tweet):
            log("dedup: shitpost too similar, retrying")
            continue
        return {"kind": "text", "text": tweet}
    return None


# ============================================================
# PHOTOS
# ============================================================

POLLINATIONS_URL = "https://image.pollinations.ai/prompt"
POLLINATIONS_HEADERS = {"Referer": "https://pollinations.ai", "User-Agent": "Mozilla/5.0"}
PHOTO_STYLE = ("realistic candid smartphone photo, natural light, slightly imperfect framing, "
               "no text, no watermark, no people facing camera")


def _pollinations(prompt: str) -> str | None:
    seed = random.randint(1, 10**9)
    url = (f"{POLLINATIONS_URL}/{urllib.parse.quote(prompt + ', ' + PHOTO_STYLE)}"
           f"?width=1024&height=1024&model=flux&seed={seed}&nologo=true")
    out = MEDIA_DIR / f"a22_{datetime.now().strftime('%m%d_%H%M%S')}_{seed}.jpg"
    for attempt in range(3):
        try:
            r = requests.get(url, headers=POLLINATIONS_HEADERS, timeout=120)
            if r.ok and "image" in r.headers.get("content-type", "") and len(r.content) > 15000:
                out.write_bytes(r.content)
                # crop the bottom strip where the free tier stamps its logo
                img = Image.open(out).convert("RGB")
                w, h = img.size
                img.crop((0, 0, w, int(h * 0.92))).save(out, quality=92)
                return str(out)
            log(f"pollinations returned {r.status_code}")
        except Exception as e:
            log(f"pollinations error: {e}")
        time.sleep(30)
    return None


def get_photo(post: dict) -> str | None:
    if pexels_media.KEY:
        p = pexels_media.photo(post["photo_query"], orientation="landscape")
        if p:
            return p
    return _pollinations(post["photo_prompt"])


# ============================================================
# SCHEDULE
# ============================================================

def _rand_time(day: datetime, window) -> str:
    (h1, m1), (h2, m2) = window
    start = day.replace(hour=h1, minute=m1, second=0, microsecond=0)
    end = day.replace(hour=h2, minute=m2, second=0, microsecond=0)
    t = start + timedelta(seconds=random.randint(0, int((end - start).total_seconds())))
    return t.strftime("%H:%M")


def _state() -> dict:
    s = _load_json(STATE_FILE, {})
    today = datetime.now().strftime("%Y-%m-%d")
    now = datetime.now()
    if s.get("date") != today or s.get("spec_version") != SPEC_VERSION:
        weekday = now.weekday() < 5
        if s.get("date") != today:
            s["done"] = []
            s["follows_today"] = 0
        s["date"] = today
        s["spec_version"] = SPEC_VERSION
        s["targets"] = {
            k: _rand_time(now, v["window"]) for k, v in SLOT_SPECS.items()
            if (v["days"] == "all" or (v["days"] == "weekday") == weekday) and random.random() < v["chance"]
        }
    week = now.strftime("%G-W%V")
    if s.get("outing_week") != week:
        # pick Saturday or Sunday of this ISO week
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        day = monday + timedelta(days=random.choice([5, 6]))
        s["outing_week"] = week
        s["outing_at"] = f"{day.strftime('%Y-%m-%d')} {_rand_time(day, OUTING_SPEC['window'])}"
        s["outing_place"] = random.choice(BANGALORE_PLACES)
        s["outing_done"] = False
    _save_json(STATE_FILE, s)
    return s


def _slot_time(kind: str) -> str | None:
    """Scheduled HH:MM for a photo slot (falls back to the window start)."""
    s = _load_json(STATE_FILE, {})
    if kind == "outing":
        return (s.get("outing_at") or "").split(" ")[-1] or None
    if kind in s.get("targets", {}):
        return s["targets"][kind]
    spec = SLOT_SPECS.get(kind)
    return "%02d:%02d" % spec["window"][0] if spec else None


def due_slot() -> str | None:
    """The photo slot that should be posted now, or None for a text shitpost."""
    s = _state()
    now = datetime.now()
    if not s.get("outing_done"):
        at = datetime.strptime(s["outing_at"], "%Y-%m-%d %H:%M")
        if at <= now <= at + timedelta(hours=3):
            return "outing"
    for kind, hhmm in sorted(s["targets"].items(), key=lambda kv: kv[1]):
        if kind not in SLOT_SPECS:
            continue
        if kind in s["done"]:
            continue
        h, m = map(int, hhmm.split(":"))
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        (eh, em) = SLOT_SPECS[kind]["window"][1]
        late_limit = now.replace(hour=eh, minute=em, second=0, microsecond=0) + timedelta(minutes=60)
        if target <= now <= late_limit:
            return kind
    return None


def mark_slot_done(kind: str):
    s = _state()
    if kind == "outing":
        s["outing_done"] = True
    elif kind not in s["done"]:
        s["done"].append(kind)
    _save_json(STATE_FILE, s)


def is_active_hour() -> bool:
    h = datetime.now().hour
    if ACTIVE_START <= ACTIVE_END:
        return ACTIVE_START <= h < ACTIVE_END
    return h >= ACTIVE_START or h < ACTIVE_END


def pick_story() -> str | None:
    """A life story that fits the current hour and hasn't been told today."""
    h = datetime.now().hour
    done = _state()["done"]
    options = [k for k, ((a, b), _, _) in STORY_MOMENTS.items()
               if a <= h < b and f"story:{k}" not in done]
    return random.choice(options) if options else None


def _media_gap_ok() -> bool:
    """Stories with media only if the last media post was MEDIA_MIN_GAP_MIN+ minutes ago."""
    last = _load_json(STATE_FILE, {}).get("last_media_ts", 0)
    return time.time() - last >= MEDIA_MIN_GAP_MIN * 60


def mark_media_posted():
    s = _state()
    s["last_media_ts"] = time.time()
    _save_json(STATE_FILE, s)


def get_media(post: dict) -> str | None:
    """A short Pexels video clip sometimes, otherwise a photo."""
    if pexels_media.KEY and random.random() < VIDEO_SHARE:
        v = pexels_media.video(post["photo_query"], orientation="portrait")
        if v:
            return v
    return get_photo(post)


def build_next_post() -> dict | None:
    slot = due_slot()
    story = pick_story() if not slot and _media_gap_ok() and random.random() < STORY_SHARE else None
    if story:
        _, brief, photo = STORY_MOMENTS[story]
        slot = f"story:{story}"
        post = make_photo_post(slot, "a 'this happened today' life story tweet: " + brief, photo, story=True)
    elif slot == "outing":
        place = _state()["outing_place"]
        post = make_photo_post("outing", OUTING_SPEC["brief"].format(place=place),
                               OUTING_SPEC["photo"].format(place=place))
    elif slot:
        spec = SLOT_SPECS[slot]
        post = make_photo_post(slot, spec["brief"], spec["photo"])
    else:
        return make_shitpost()
    if not post:
        return None
    media = get_media(post)
    if not media:
        log(f"no media for {slot}; posting the caption as text")
    post["media"] = media
    return post


# ============================================================
# POSTING
# ============================================================

def post_tweet(page, text: str, media: str | None = None) -> bool:
    text = config.append_relevant_hashtags(text)
    if DRY_RUN:
        log(f"[dry-run] would post{' + photo ' + media if media else ''}: {text}")
        return True
    try:
        open_new_post_compose(page)
        human_pause(1, 2)
        box = wait_for_compose_box(page, timeout_ms=15000)
        box.click()
        for i, line in enumerate(text.split("\n")):
            if i:
                page.keyboard.press("Shift+Enter")
            if line:
                human_type(box, line)
        human_pause(0.8, 1.5)
        is_video = bool(media) and media.lower().endswith(".mp4")
        if media:
            page.locator("div[role='dialog'] input[type='file']").first.set_input_files(os.path.abspath(media))
            try:
                page.locator("div[role='dialog'] button[aria-label^='Remove ']").first.wait_for(
                    state="visible", timeout=90000 if is_video else 30000)
            except Exception:
                log("media preview never appeared")
                discard_compose(page)
                return False

        btn = None
        deadline = time.time() + (240 if is_video else 60)   # videos must finish processing first
        while time.time() < deadline and not btn:
            btn = find_post_button(page)
            if not btn:
                time.sleep(1)
        if not btn:
            log("post button never enabled")
            discard_compose(page)
            return False
        human_pause(0.8, 1.6)
        try:
            btn.click(timeout=5000)
        except Exception:
            btn.click(force=True, timeout=5000)

        end = time.time() + (120 if is_video else 45)
        while time.time() < end:
            if not compose_dialog_open(page):
                human_pause(2, 3)
                return True
            time.sleep(1)
        log("compose dialog still open after Post")
        discard_compose(page)
        return False
    except Exception as e:
        log(f"post error: {e}")
        discard_compose(page)
        return False


# ============================================================
# ENGAGEMENT (verified replies, likes, follows)
# ============================================================

_followed = set(_load_json(FOLLOWED_FILE, []))
_seen_tweets: set[str] = set()


def _like(tweet_el) -> bool:
    try:
        btn = tweet_el.locator("[data-testid='like']").first
        if btn.count() and btn.is_visible():
            if not DRY_RUN:
                safe_click(btn)
            return True
    except Exception:
        pass
    return False


FOLLOW_QUERIES = [
    "bangalore", "bengaluru startup", "founder india", "indian developer", "product manager india",
    "building in public", "indie hacker", "tech twitter india", "software engineer", "startup founder",
    "ai builder", "web developer", "data scientist india", "student developer", "designer india",
    "content creator india", "growth marketing", "saas founder", "college student india", "cricket india",
]


def engage_profile(page, handle: str) -> tuple[int, int]:
    """Like the 2 latest own posts of a just-followed account and reply to 1, so they notice us."""
    likes = replies = 0
    try:
        page.goto(f"https://x.com/{handle}", wait_until="domcontentloaded", timeout=30000)
        human_pause(4, 6)
        for t in page.locator("article[data-testid='tweet']").all()[:8]:
            if likes >= 2:
                break
            ctx = t.locator("[data-testid='socialContext']")
            if ctx.count() and "pinned" in (ctx.first.inner_text(timeout=1000) or "").lower():
                continue                                  # old pinned post
            if (a18._tweet_author(t) or "").lower() != handle or a18._is_promoted(t):
                continue                                  # reposts of other people
            tid = a18._tweet_id(t)
            if not tid or tid in _seen_tweets:
                continue
            _seen_tweets.add(tid)
            if _like(t):
                likes += 1
                human_pause(0.8, 1.8)
            text = a18._tweet_text(t)
            if config.ENABLE_REPLIES and replies == 0 and text and len(text) >= 12 and tid not in a18._replied_this_session:
                reply = a18.generate_positive_reply(text, handle, a18.detect_language(text))
                if reply and not is_duplicate(reply, threshold=0.7) and \
                        a18._post_reply(page, t, reply, tid, dry_run=DRY_RUN):
                    if not DRY_RUN:
                        a18._mark_replied(tid)
                    replies += 1
                    log(f"replied new follow @{handle}: {reply[:90]}")
                    human_pause(2, 4)
    except Exception as e:
        log(f"engage @{handle} failed: {e}")
    log(f"engaged new follow @{handle}: {likes} likes, {replies} replies")
    return likes, replies


def follow_from_search(page, budget: int) -> int:
    """Follow up to `budget` new verified accounts straight from X people search."""
    done = 0
    for _ in range(3):                      # up to 3 different searches
        if done >= budget:
            break
        q = random.choice(FOLLOW_QUERIES)
        try:
            page.goto(f"https://x.com/search?q={urllib.parse.quote(q)}&f=user",
                      wait_until="domcontentloaded", timeout=30000)
            human_pause(4, 6)
            # only cells that carry a verified badge AND a follow/following button
            cells = page.locator("[data-testid='UserCell']:has(svg[data-testid='icon-verified'])"
                                 ":has(button[data-testid$='-follow'])")
            n = cells.count()
            skipped = {"known": 0, "following": 0, "no_handle": 0, "hidden_btn": 0}
            for i in range(min(n, 40)):
                if done >= budget:
                    break
                href = cells.nth(i).get_attribute("data-href") or ""
                # pin the cell by href: once followed it drops out of the filtered `cells` list
                cell = page.locator(f"[data-testid='UserCell'][data-href='{href}']").first
                handle = href.strip("/").lower()
                if not handle:
                    skipped["no_handle"] += 1
                    continue
                if handle in _followed:
                    skipped["known"] += 1
                    continue
                if cell.locator("button[data-testid='x-unfollow']").count():
                    _followed.add(handle)       # already following
                    skipped["following"] += 1
                    continue
                btn = cell.locator("button[data-testid='x-follow']").first
                if not btn.count():
                    skipped["hidden_btn"] += 1
                    continue
                btn.scroll_into_view_if_needed(timeout=5000)
                if DRY_RUN:
                    log(f"[dry-run] would follow @{handle}")
                    done += 1
                    continue
                safe_click(btn, page)
                human_pause(1.5, 3)
                if cell.locator("button[data-testid$='-unfollow']").count():
                    _followed.add(handle)
                    done += 1
                    st = _state()
                    st["follows_today"] = st.get("follows_today", 0) + 1
                    _save_json(STATE_FILE, st)
                    log(f"followed @{handle} (search: {q})")
                    _save_json(FOLLOWED_FILE, sorted(_followed))
                    engage_profile(page, handle)
                    break                       # left the search page; next search reloads it
                else:
                    log(f"follow @{handle}: clicked but button did not change")
            if not done:
                log(f"follow search '{q}': {n} verified candidates, none followed, skipped {skipped}")
        except Exception as e:
            log(f"follow search '{q}' failed: {e}")
    _save_json(FOLLOWED_FILE, sorted(_followed))
    try:
        page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
        human_pause(3, 5)
    except Exception:
        pass
    return done


def engage(page, own_handle: str, until: float, reply_budget: int, follow_budget: int) -> dict:
    """Work the home timeline until `until` or budgets run out."""
    stats = {"replies": 0, "likes": 0, "follows": 0}
    if not config.ENABLE_REPLIES:
        return stats
    if "/home" not in page.url:
        page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
        human_pause(3, 5)

    idle_scrolls = 0
    while time.time() < until - 60 and stats["replies"] < reply_budget:
        if idle_scrolls >= 10:   # feed ran dry - reload for fresh posts
            page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
            human_pause(4, 6)
            idle_scrolls = 0
        acted = False
        tweets = page.locator("article[data-testid='tweet']").all()
        for t in tweets:
            if time.time() >= until - 60 or stats["replies"] >= reply_budget:
                break
            tid = a18._tweet_id(t)
            if not tid or tid in _seen_tweets:
                continue
            _seen_tweets.add(tid)
            author = a18._tweet_author(t)
            if not author or author == own_handle or a18._is_promoted(t) or not a18._is_verified_author(t):
                continue
            if tid in a18._replied_this_session:
                continue
            text = a18._tweet_text(t)
            if not text or len(text) < 12:
                continue

            if _like(t):
                stats["likes"] += 1
                human_pause(0.8, 1.8)
            reply = a18.generate_positive_reply(text, author, a18.detect_language(text))
            if reply and not is_duplicate(reply, threshold=0.7):
                if a18._post_reply(page, t, reply, tid, dry_run=DRY_RUN):
                    if not DRY_RUN:
                        a18._mark_replied(tid)
                    stats["replies"] += 1
                    log(f"replied @{author}: {reply[:90]}")
                    acted = True
                    if REPLY_GAP[1] > 0:
                        human_pause(*REPLY_GAP)
        if not acted:
            idle_scrolls += 1
        human_scroll(page, random.randint(2, 4))
        human_pause(1.5, 3)

    if follow_budget and time.time() < until:
        stats["follows"] = follow_from_search(page, follow_budget)
    return stats


# ============================================================
# QUOTES (quote-post trending / viral posts, no politics)
# ============================================================

QUOTED_FILE = Path("agent22_quoted.json")
_quoted = set(_load_json(QUOTED_FILE, []))

# topic keywords that suit the persona. Never search "any viral post": that
# surfaces thirst-trap / NSFW content.
QUOTE_TOPICS = config.NICHE_SEARCH_TERMS
QUOTE_MIN_FAVES = [500, 1000, 2000, 5000]

# hard filter before the LLM even sees the post
POLITICS_RE = re.compile(
    r"\b(modi|bjp|congress|rahul gandhi|kejriwal|aap|yogi|owaisi|rss|election|elections|vote|voting|voter|"
    r"minister|parliament|lok sabha|rajya sabha|government|govt|opposition|party|trump|biden|harris|"
    r"democrat|republican|maga|liberal|leftist|right[- ]wing|woke|immigra\w*|israel|gaza|palestin\w*|"
    r"hamas|ukraine|russia|putin|zelensky|pakistan|china|war|army|military|terror\w*|bomb\w*|"
    r"hindu|muslim|islam\w*|christian|sikh|caste|religio\w*|temple|mosque|church|protest\w*|riot\w*|"
    r"killed|murder\w*|rape\w*|dead|death|died|accident|tragedy|shooting|abortion|gun|police|court|"
    r"supreme court|judge|tax|budget|policy|sanction\w*|nsfw|onlyfans|porn\w*|sex\w*|crypto|giveaway|"
    r"hot|sexy|thirst\w*|bikini|feelings|crush|date me|rate me|rate my|cosplay|outfit|body|baddie|"
    r"girlfriend|boyfriend|single|dm me|link in bio|subscribe)\b",
    re.I)


def _quote_search_url() -> tuple[str, str]:
    topic = random.choice(QUOTE_TOPICS)
    since = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    # text-only posts (-filter:media): keeps out thirst-trap photos/videos
    q = (f"{topic} min_faves:{random.choice(QUOTE_MIN_FAVES)} filter:blue_verified lang:en "
         f"-filter:replies -filter:media -filter:links since:{since}").strip()
    return f"https://x.com/search?q={urllib.parse.quote(q)}&f=top", q


def make_quote_text(post_text: str, author: str) -> str | None:
    system = PERSONA + (
        " You are quote-posting a recent, popular AI, quantum computing, or technology post. Write ONE short "
        "comment that adds an accurate insight or useful perspective. Don't summarize or praise it generically. "
        "Max 200 characters, 1-2 lines, no hashtags, no @mentions, no links. "
        "If the post touches politics, religion, war, tragedy, death, crime, health scares, NSFW, money "
        "scams, or anything controversial; or is flirty, suggestive, about someone's looks or body, "
        "dating bait or engagement bait ('rate me', 'reply if'); or you can't understand it, output exactly SKIP."
    )
    for _ in range(3):
        raw = _llm(system, f"Viral post by @{author}:\n\"\"\"{post_text[:600]}\"\"\"\n"
                           f"Do not repeat these recent posts: {_recent_texts(15)}",
                   max_tokens=200, temperature=1.0)
        if not raw:
            continue
        if raw.strip().upper().startswith("SKIP"):
            return None
        lines = [l.strip() for l in raw.strip().split("\n") if l.strip()][:3]
        text = _clean_tweet("\n".join(lines))
        text = re.sub(r"@\w+", "", text).strip()
        if not (8 < len(text) <= 230) or POLITICS_RE.search(text):
            continue
        if is_duplicate(text, threshold=0.6):
            continue
        return text
    return None


# the quote composer is a textarea (new UI) or a contenteditable editor (old UI, still used on search pages)
QUOTE_BOX = "div[role='dialog'] textarea, div[role='dialog'] [contenteditable='true']"


def _open_quote_dialog(page, tweet_el) -> bool:
    """Repost button -> 'Quote' in the menu -> compose dialog with the post embedded."""
    try:
        btn = tweet_el.locator("[data-testid='retweet'], [data-testid='unretweet']").first
        btn.scroll_into_view_if_needed(timeout=5000)
        safe_click(btn, page)
        human_pause(0.8, 1.5)
        item = page.locator("[role='menuitem']").filter(has_text=re.compile(r"^\s*Quote\s*$")).first
        item.wait_for(state="visible", timeout=5000)
        try:
            item.click(timeout=5000)
        except Exception:
            item.click(force=True, timeout=5000)
        page.locator(QUOTE_BOX).first.wait_for(state="visible", timeout=10000)
        return True
    except Exception as e:
        log(f"quote menu failed: {e}")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False


def quote_post(page, tweet_el, text: str, author: str, tid: str) -> bool:
    if DRY_RUN:
        log(f"[dry-run] would quote @{author}/{tid}: {text}")
        return True
    if not _open_quote_dialog(page, tweet_el):
        return False
    try:
        box = page.locator(QUOTE_BOX).first
        box.click()
        for i, line in enumerate(text.split("\n")):
            if i:
                page.keyboard.press("Shift+Enter")
            if line:
                human_type(box, line)
        human_pause(0.8, 1.5)
        btn = None
        deadline = time.time() + 30
        while time.time() < deadline and not btn:
            btn = find_post_button(page)
            if not btn:
                time.sleep(1)
        if not btn:
            log("quote: post button never enabled")
            discard_compose(page)
            return False
        human_pause(0.6, 1.2)
        btn.click(timeout=5000)
        end = time.time() + 45
        while time.time() < end:
            boxes = page.locator(QUOTE_BOX)
            if not boxes.count() or not boxes.first.is_visible():
                human_pause(2, 3)
                return True
            time.sleep(1)
        log("quote: dialog still open after Post")
        discard_compose(page)
    except Exception as e:
        log(f"quote error: {e}")
        discard_compose(page)
    return False


def quote_round(page, own_handle: str, until: float, budget: int) -> dict:
    """Find viral posts via top search and quote up to `budget` of them before `until`."""
    stats = {"quotes": 0, "likes": 0, "skipped": 0}
    searches = 0
    while stats["quotes"] < budget and time.time() < until - 60 and searches < 4:
        searches += 1
        url, q = _quote_search_url()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            human_pause(4, 6)
        except Exception as e:
            log(f"quote search failed: {e}")
            continue
        for _ in range(4):                               # a few scrolls per search
            for t in page.locator("article[data-testid='tweet']").all():
                if stats["quotes"] >= budget or time.time() >= until - 60:
                    break
                tid = a18._tweet_id(t)
                if not tid or tid in _quoted or tid in _seen_tweets:
                    continue
                _seen_tweets.add(tid)
                author = a18._tweet_author(t)
                if not author or author == own_handle or a18._is_promoted(t):
                    continue
                if not a18._is_verified_author(t):          # quote verified accounts only
                    continue
                if t.locator("[data-testid='tweetPhoto'], [data-testid='videoPlayer'], video, "
                             "img[src*='pbs.twimg.com/media'], img[src*='video_thumb']").count():
                    continue                                # text-only posts (no thirst-trap media)
                text = a18._tweet_text(t)
                if not text or len(text) < 20 or POLITICS_RE.search(text):
                    stats["skipped"] += 1
                    continue
                qt = make_quote_text(text, author)
                if not qt:
                    stats["skipped"] += 1
                    continue
                if _like(t):
                    stats["likes"] += 1
                    human_pause(0.8, 1.6)
                if quote_post(page, t, qt, author, tid):
                    stats["quotes"] += 1
                    _quoted.add(tid)
                    if not DRY_RUN:
                        _save_json(QUOTED_FILE, sorted(_quoted)[-5000:])
                    remember(qt, "quote", None)
                    log(f"QUOTED @{author} ({q}): {qt[:100].replace(chr(10), ' / ')}")
                    human_pause(5, 10)
                    break                                 # page changed after posting; re-read articles
            if stats["quotes"] >= budget or time.time() >= until - 60:
                break
            human_scroll(page, random.randint(2, 3))
            human_pause(1.5, 3)
    try:
        page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
        human_pause(2, 4)
    except Exception:
        pass
    return stats


# ============================================================
# MAIN LOOP
# ============================================================

def _own_handle(page) -> str:
    try:
        link = page.locator("a[data-testid='AppTabBar_Profile_Link']").first
        return (link.get_attribute("href", timeout=5000) or "").strip("/").lower()
    except Exception:
        return ""


def run_session(once: bool = False) -> bool:
    """One browser session. Returns False if logged out (caller should stop)."""
    global _posts_published
    replies_per_cycle = (
        max(1, round(REPLIES_PER_HOUR / POSTS_PER_HOUR))
        if config.ENABLE_REPLIES and REPLIES_PER_HOUR > 0
        else (10**6 if config.ENABLE_REPLIES else 0)
    )
    with Browser() as browser:
        page = browser.page
        page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30000)
        human_pause(3, 5)
        if not ensure_logged_in(page):
            log("not logged in - run login_setup.py")
            return False
        own = _own_handle(page)
        log(f"logged in as @{own}")

        for _ in range(POSTS_PER_BROWSER_SESSION):
            if not is_active_hour():
                log("outside active hours")
                return True
            rate_limit_gap = max(POST_MIN_GAP_SECONDS, 3600 / POSTS_PER_HOUR)
            gap = max(rate_limit_gap, gap_after_post(_posts_published + 1))

            post = build_next_post()
            media_cooldown = 1.0
            if post:
                ok = post_tweet(page, post["text"], post.get("media"))
                if ok:
                    _posts_published += 1
                    remember(post["text"], post["kind"], post.get("media"))
                    if post["kind"] != "text" and not DRY_RUN:
                        mark_slot_done(post["kind"])
                    media = post.get("media")
                    if media:
                        media_cooldown = MEDIA_COOLDOWN
                        if not DRY_RUN:
                            mark_media_posted()
                    tag = (" +video" if media.endswith(".mp4") else " +photo") if media else ""
                    log(f"POSTED [{post['kind']}]{tag}: {post['text'][:100]}")
                else:
                    log(f"FAILED to post [{post['kind']}]")
            else:
                log("could not generate a unique post this cycle")

            cycle_end = time.time() + gap * random.uniform(1.0, 1.15) * media_cooldown
            if not config.ENABLE_REPLIES:
                log("posting-only cycle; engagement actions are disabled")
            elif ENGAGE_MODE == "quote":
                per_cycle = QUOTES_PER_HOUR / POSTS_PER_HOUR
                budget = int(per_cycle) + (1 if random.random() < per_cycle % 1 else 0)
                if budget:
                    st = quote_round(page, own, cycle_end, budget)
                    log(f"quotes: {st['quotes']} quoted, {st['likes']} likes, {st['skipped']} skipped")
            else:
                s = _state()
                follow_budget = 1 if s.get("follows_today", 0) < FOLLOWS_PER_DAY else 0
                st = engage(page, own, cycle_end, replies_per_cycle, follow_budget)
                log(f"engage: {st['replies']} replies, {st['likes']} likes, {st['follows']} follows")
            if once:
                return True
            wait = cycle_end - time.time()
            if wait > 0:
                time.sleep(wait)
    return True


def main():
    global DRY_RUN
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="generate and print, never touch X")
    ap.add_argument("--once", action="store_true", help="one post + one engagement round, then exit")
    args = ap.parse_args()
    DRY_RUN = args.dry_run

    if not acquire_lock():
        log("another agent22 is already running - exiting")
        return

    # keep Windows awake (no idle sleep) while this process runs - lid-close
    # safe as long as the lid action is "Do nothing"
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        log("sleep blocked while agent22 runs")
    except Exception:
        pass

    engage_desc = ("disabled (posting-only)" if not config.ENABLE_REPLIES else
                   f"{QUOTES_PER_HOUR:g} quotes/hr (viral posts)" if ENGAGE_MODE == "quote"
                   else f"{REPLIES_PER_HOUR:g} replies/hr")
    log(f"agent22 start | {POSTS_PER_HOUR:g} posts/hr, {engage_desc}, story share {STORY_SHARE:g}, "
        f"video share {VIDEO_SHARE:g}, "
        f"{FOLLOWS_PER_DAY} follows/day | active {ACTIVE_START}:00-{ACTIVE_END}:00 | "
        f"photos: {'pexels' if pexels_media.KEY else 'pollinations (AI)'}")

    if DRY_RUN:
        for _ in range(3 if args.once else 6):
            post = build_next_post()
            log(f"[dry-run] {post['kind'] if post else '-'} | media={post.get('media') if post else None} | "
                f"{post['text'] if post else 'generation failed'}")
        return

    failures = 0
    while True:
        if not is_active_hour():
            log("sleeping - outside active hours")
            time.sleep(600)
            continue
        try:
            if not run_session(once=args.once):
                return
            failures = 0
            if args.once:
                return
        except Exception as e:
            failures += 1
            log(f"session crashed ({e}); restarting in {min(300, 30 * failures)}s")
            time.sleep(min(300, 30 * failures))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("stopped by user")
