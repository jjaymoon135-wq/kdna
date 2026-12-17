#!/usr/bin/env python3
# ==========================================================================
#  KOREA CRE RADAR  —  ENGINE
#  Fetches Korean-company news, has Claude filter + summarize it, and writes
#  a single skimmable webpage (docs/index.html) that GitHub Pages serves.
#
#  You normally never touch this file. Tune config.py instead.
# ==========================================================================

import os
import re
import csv
import sys
import json
import html
import time
import urllib.parse
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import feedparser
import requests

import config

# Display timezone (page timestamps + what counts as "today" on the Latest tab)
try:
    DISPLAY_TZ = ZoneInfo(getattr(config, "DISPLAY_TZ", "America/Los_Angeles"))
except Exception:                      # tz database missing -> fall back to UTC
    DISPLAY_TZ = timezone.utc

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

GOOGLE_NEWS = "https://news.google.com/rss/search"


# --------------------------------------------------------------------------
# STEP 1 — FETCH
# --------------------------------------------------------------------------
def google_news_url(query, lang):
    """Build a Google News RSS search URL for one query in one language."""
    q = urllib.parse.quote(query)
    if lang == "ko":
        params = "hl=ko&gl=KR&ceid=KR:ko"
    else:
        params = "hl=en-US&gl=US&ceid=US:en"
    return f"{GOOGLE_NEWS}?q={q}&{params}"


def fetch_rss_feeds():
    """Pull items from extra Korean tech-media RSS feeds in config. Each feed is
    independent: a broken or slow feed is skipped, never breaks the run."""
    items = []
    feeds = getattr(config, "NEWS_RSS_FEEDS", [])
    if not feeds:
        return items
    cutoff = datetime.now(timezone.utc) - timedelta(hours=config.LOOKBACK_HOURS)
    for url in feeds:
        try:
            feed = feedparser.parse(url)
            outlet = getattr(getattr(feed, "feed", None), "title", "") or ""
            for entry in feed.entries:
                published = None
                if getattr(entry, "published_parsed", None):
                    published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                if published and published < cutoff:
                    continue
                items.append({
                    "title": clean_title(entry.get("title", "")),
                    "link": entry.get("link", ""),
                    "source": outlet,
                    "published": published.isoformat() if published else "",
                    "lang": "ko",
                    "query": "rss",
                })
        except Exception as e:
            print(f"  ! rss feed failed ({url}): {e}", file=sys.stderr)
            continue
        time.sleep(0.3)
    if items:
        print(f"  +{len(items)} from {len(feeds)} RSS feeds")
    return items


def fetch_naver():
    """Optional: Naver News search. Runs only if both NAVER_CLIENT_ID and
    NAVER_CLIENT_SECRET env vars are set; otherwise skipped silently."""
    cid = os.environ.get("NAVER_CLIENT_ID", "")
    csec = os.environ.get("NAVER_CLIENT_SECRET", "")
    if not (cid and csec):
        return []
    import email.utils
    headers = {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": csec}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=config.LOOKBACK_HOURS)
    items = []
    for q in getattr(config, "NAVER_QUERIES", []):
        try:
            r = requests.get(
                "https://openapi.naver.com/v1/search/news.json",
                headers=headers,
                params={"query": q, "display": 30, "sort": "date"},
                timeout=30,
            )
            r.raise_for_status()
            for it in r.json().get("items", []):
                published = None
                try:
                    published = email.utils.parsedate_to_datetime(it.get("pubDate", ""))
                    if published and published.tzinfo is None:
                        published = published.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    pass
                if published and published < cutoff:
                    continue
                title = clean_title(re.sub(r"<[^>]+>", "", it.get("title", "")))
                items.append({
                    "title": title,
                    "link": it.get("originallink") or it.get("link", ""),
                    "source": "Naver",
                    "published": published.isoformat() if published else "",
                    "lang": "ko",
                    "query": q,
                })
        except Exception as e:
            print(f"  ! naver failed ('{q}'): {e}", file=sys.stderr)
            continue
        time.sleep(0.3)
    if items:
        print(f"  +{len(items)} from Naver")
    return items


def fetch_all():
    """Run every query, collect raw items. Returns list of dicts."""
    items = []
    jobs = [(q, "ko") for q in config.QUERIES_KO] + \
           [(q, "en") for q in config.QUERIES_EN] + \
           [(q, "ko") for q in config.QUERIES_SECONDARY_KO] + \
           [(q, "en") for q in config.QUERIES_SECONDARY_EN] + \
           [(q, "ko") for q in getattr(config, "QUERIES_SUPPLIER_KO", [])] + \
           [(q, "en") for q in getattr(config, "QUERIES_SUPPLIER_EN", [])]

    # Each watchlist name becomes its own search so we catch it by name.
    # Language is guessed by whether the name contains Hangul.
    for name in getattr(config, "WATCHLIST", []):
        lang = "ko" if re.search(r"[가-힣]", name) else "en"
        jobs.append((f'{name} 미국' if lang == "ko" else f"{name} US", lang))
        jobs.append((name, lang))

    # One English + one Korean search per market, plus community searches
    for m in getattr(config, "MARKETS", []):
        if m.get("q_en"): jobs.append((m["q_en"], "en"))
        if m.get("q_ko"): jobs.append((m["q_ko"], "ko"))
    jobs += list(getattr(config, "MARKET_COMMUNITY_QUERIES", []))

    # Drop repeated searches (same query + language) so we never fetch twice
    jobs = list(dict.fromkeys(jobs))

    cutoff = datetime.now(timezone.utc) - timedelta(hours=config.LOOKBACK_HOURS)

    for query, lang in jobs:
        url = google_news_url(query, lang)
        try:
            feed = feedparser.parse(url)
        except Exception as e:
            print(f"  ! fetch failed for '{query}' ({lang}): {e}", file=sys.stderr)
            continue

        for entry in feed.entries:
            # published time (fall back to now if missing)
            published = None
            if getattr(entry, "published_parsed", None):
                published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
            if published and published < cutoff:
                continue

            source = ""
            if getattr(entry, "source", None) and getattr(entry.source, "title", None):
                source = entry.source.title

            items.append({
                "title": clean_title(entry.get("title", "")),
                "link": entry.get("link", ""),
                "source": source,
                "published": published.isoformat() if published else "",
                "lang": lang,
                "query": query,
            })
        time.sleep(0.4)  # be polite to Google News

    # Extra sources (both optional, both fail-safe)
    items += fetch_rss_feeds()
    items += fetch_naver()

    print(f"  fetched {len(items)} raw items")
    return items


def clean_title(t):
    """Google News appends ' - Source' to titles; trim it and unescape."""
    t = html.unescape(t or "").strip()
    # strip trailing ' - Publisher'
    t = re.sub(r"\s+-\s+[^-]+$", "", t) if t.count(" - ") else t
    return t.strip()


# --------------------------------------------------------------------------
# STEP 2 — DEDUP  (story-level, not just identical titles)
# --------------------------------------------------------------------------
def normalize(t):
    return re.sub(r"[^\w가-힣]", "", (t or "").lower())


def title_trigrams(t):
    """Character 3-grams of the normalized title. Works for Korean and English
    without a tokenizer, and lets us measure how similar two headlines are."""
    n = normalize(t)
    if len(n) < 3:
        return {n} if n else set()
    return {n[i:i + 3] for i in range(len(n) - 2)}


def similar(a, b, thresh):
    """True if two trigram sets overlap enough to be the same story."""
    if not a or not b:
        return False
    inter = len(a & b)
    if inter == 0:
        return False
    return inter / len(a | b) >= thresh


def dedup(items, rejected=None):
    """Collapse the same story told by many outlets. Keeps the newest copy of
    each distinct story, so broadening sources doesn't flood the page with
    near-identical headlines."""
    items = [it for it in items if normalize(it.get("title", ""))]
    # newest first so the copy we keep is the freshest
    items.sort(key=lambda x: x.get("published", ""), reverse=True)

    thresh = getattr(config, "DEDUP_SIMILARITY", 0.6)
    kept, kept_grams = [], []
    for it in items:
        g = title_trigrams(it["title"])
        if any(similar(g, kg, thresh) for kg in kept_grams):
            if rejected is not None:
                rejected.append(("similar headline", it))
            continue
        kept.append(it)
        kept_grams.append(g)

    capped = kept[: config.MAX_ITEMS_TO_JUDGE]
    if rejected is not None:
        rejected += [("over the daily limit", it) for it in kept[config.MAX_ITEMS_TO_JUDGE:]]
    print(f"  {len(capped)} items after dedup (from {len(items)})")
    return capped


def dedup_signals(signals):
    """Second, lighter story-dedup on the AI's KEPT signals — catches any
    near-duplicate that survived across separate AI chunks. Runs on the AI's
    clean summaries, which are near-identical for the same event, so it uses a
    higher threshold than raw-title dedup."""
    thresh = getattr(config, "DEDUP_SIGNAL_SIMILARITY", 0.5)
    out, grams = [], []
    for s in sorted(signals, key=lambda x: x.get("published", ""), reverse=True):
        g = title_trigrams(s.get("en", "") or s.get("title", ""))
        if any(similar(g, kg, thresh) for kg in grams):
            continue
        out.append(s)
        grams.append(g)
    return out


def recent_stories(archive, days=None, limit=None):
    """Stories first seen on the page within the last few days, newest first."""
    days = days or getattr(config, "RECENT_DAYS", 5)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = [a for a in archive
            if (a.get("first_seen") or "") >= cutoff and (a.get("en") or a.get("title"))]
    rows.sort(key=lambda a: a.get("first_seen", ""), reverse=True)
    return rows[:limit] if limit else rows


def recent_for_prompt(archive):
    """Distinct recent stories to show the AI (repeats collapsed to save tokens)."""
    limit = getattr(config, "RECENT_LIMIT", 80)
    return dedup_signals(recent_stories(archive))[:limit]


def drop_repeats(signals, archive):
    """Safety net behind the AI: drop new signals whose wording is nearly the same
    as a story already on the page in the last few days."""
    thresh = getattr(config, "DEDUP_CROSSDAY_SIMILARITY", 0.4)
    grams = [title_trigrams(r.get("en") or r.get("title", "")) for r in recent_stories(archive)]
    out = []
    for s in signals:
        g = title_trigrams(s.get("en") or s.get("title", ""))
        if any(similar(g, kg, thresh) for kg in grams):
            continue
        out.append(s)
    return out


# --------------------------------------------------------------------------
# STEP 3 — AI FILTER + SUMMARIZE  (one batched call)
# --------------------------------------------------------------------------
def build_prompt(items, recent=None):
    cats = ", ".join(f'"{c["key"]}" ({c["label"]})' for c in config.CATEGORIES)
    sectors = ", ".join(f'"{s["key"]}" ({s["label"]})' for s in config.SECTORS)
    excludes = ", ".join(config.EXCLUDE_COMPANIES)
    foreign = ", ".join(getattr(config, "FOREIGN_BLOCKLIST", []))
    numbered = "\n".join(
        f'{i}. [{it["lang"]}] {it["title"]}' for i, it in enumerate(items)
    )
    recent_block = ""
    if recent:
        lines = "\n".join(f"- {(r.get('en') or r.get('title') or '')[:110]}" for r in recent)
        recent_block = (
            "ALREADY ON THE PAGE (kept during the last few days). If a headline below "
            "reports the SAME underlying event as any line here (same company + same "
            "event, even if worded differently or from another outlet), DROP it: the "
            "reader has already seen it. Keep it only if it adds a genuinely NEW "
            "development (a new funding round, a new site, a deal completing after an "
            "announcement).\n" + lines + "\n")
    return f"""You are a research analyst for a commercial real estate team that \
serves Korean companies expanding into the United States. The team already serves \
the giant conglomerates, so your job is to surface SMALLER, gettable companies — \
mid-market firms and startups — NOT the chaebol.

From the raw headline pool below, KEEP only items that signal one of these about a \
Korean company:
- US expansion / investment / a new site, plant, HQ, R&D center or office in the US
- a funding round (venture funding, Series A/B/C, capital raise)
- an IPO or stock listing (Korea KOSDAQ/KOSPI or US Nasdaq/NYSE)
- SUPPLIER / SUBCONTRACTOR news (협력사, 하청업체, 협력업체, 부품사, 소재사, 1차/2차 \
협력사, 소부장): a Korean supplier setting up, building, expanding or buying a US \
plant, warehouse, office or subsidiary; a Korean supplier winning a contract tied to \
a US plant; or a group of Korean suppliers following a big Korean company to a US \
site (e.g. "현대차 협력사 20곳 조지아 동반 진출"). These rarely make big news but take \
large industrial footprints, so KEEP them even when the article is short or local.

*** MOST IMPORTANT RULE — THE COMPANY ITSELF MUST BE KOREAN. ***
The SUBJECT company must be founded/headquartered in South Korea. A Korean-LANGUAGE \
article is NOT enough — Korean media constantly covers FOREIGN startups, and those \
must be DROPPED even though the article is in Korean and mentions funding or the US. \
Judge the nationality of the COMPANY, not the language of the article.
- DROP a Korean-language article about a US, Chinese, Japanese, or other foreign \
company (e.g. a US AI startup raising a round, a US robotics firm, a foreign chipmaker) \
— even if it mentions Korea, Korean investors, or the US market.
- Examples of the kind of FOREIGN companies to DROP: Positron AI, Vecna Robotics, \
Lightfield, Antioch, and any other non-Korean firm. These are NOT Korean and must \
never be kept, regardless of the article's language.
- ALWAYS DROP these specific known-foreign companies if they are the subject: {foreign}.
- If you are not confident the subject company is Korean, DROP it. When unsure, exclude.

HARD EXCLUSION — drop any headline that is centrally about these big conglomerates \
or their divisions/subsidiaries: {excludes}. Also drop any other top-tier Korean \
conglomerate (chaebol) even if not named. If a small company is mentioned only as \
a SUPPLIER to one of these, and the small company is the real subject, KEEP it — \
the focus is the smaller company, not the chaebol. Likewise KEEP stories about the SUPPLIERS of a \
conglomerate's US plant as a group (named or unnamed) — the suppliers are the subject.

Also discard: general market commentary, opinion pieces, stock-price chatter, \
sports, unrelated politics.

DEDUPLICATE BY STORY, not just by wording. If several headlines report the SAME \
underlying event (same company + same event), keep only ONE — the clearest — and \
drop the rest.

{recent_block}
For every item you KEEP, provide:
- "category": exactly one signal category from: {cats}. Use "supplier" whenever the \
subject is a supplier/subcontractor/parts or materials maker moving into or growing in \
the US (even if it is also a US expansion); use "us_expansion" for other companies.
- "sector": exactly one sector from: {sectors}. Semiconductor, AI, robotics and \
deep tech are the priority; beauty, bio, retail, finance are secondary. Pick the \
best fit; use "other" only if none fit.
- "en": the headline in clear English. If already English, tidy it; if Korean, \
translate it faithfully. Keep real facts, numbers and company names exactly. Add \
nothing not in the headline. Max ~16 words.
- "ko": the same headline in natural Korean (translate if the source is English). \
Max ~25 characters. Keep real facts; add nothing.
- "us_site": true ONLY if the headline says this company has, is getting or is \
actively planning a physical presence or legal entity in the United States (plant, \
office, HQ, R&D center, warehouse, store, subsidiary, land, building, or entering \
the US market with operations). false for funding rounds, IPOs, US listings, export \
or supply contracts, trade shows and government support programs that name no such \
presence.
- "company": the main company's name in English, spelled the same way every time \
for the same company. "" if the story is about a group of companies or no single one.

Return STRICT JSON only — no prose, no markdown fences. Shape:
{{"items":[{{"i":<original number>,"category":"<category key>",\
"sector":"<sector key>","en":"<clean English headline>",\
"ko":"<자연스러운 한국어 헤드라인>","us_site":<true|false>,\
"company":"<company name>"}}]}}

If nothing qualifies, return {{"items":[]}}.

HEADLINES:
{numbered}
"""


CLAUDE_ATTEMPTS = 4          # total tries per chunk
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}


def call_claude(prompt):
    """Ask Claude to judge one chunk of headlines.

    Returns the parsed {"items": [...]} dict on success, or None if the call
    ultimately failed. None (not an empty result) matters: the caller must NOT
    mark a failed chunk as 'already judged', or those headlines would vanish.
    Busy/overloaded errors are retried with a growing wait.
    """
    if not ANTHROPIC_API_KEY:
        print("  ! no ANTHROPIC_API_KEY set — skipping AI step", file=sys.stderr)
        return None

    headers = {
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": config.CLAUDE_MODEL,
        "max_tokens": 8000,
        "messages": [{"role": "user", "content": prompt}],
    }
    for attempt in range(1, CLAUDE_ATTEMPTS + 1):
        wait = 5 * attempt * attempt            # 5s, 20s, 45s ...
        try:
            r = requests.post(ANTHROPIC_URL, headers=headers, json=payload, timeout=120)
            if r.status_code in RETRY_STATUS and attempt < CLAUDE_ATTEMPTS:
                print(f"  ! Claude busy (HTTP {r.status_code}), retry {attempt}/"
                      f"{CLAUDE_ATTEMPTS - 1} in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if r.status_code >= 400:
                # show Anthropic's own explanation (bad model name, no credit...)
                print(f"  ! Claude HTTP {r.status_code}: {r.text[:300]}", file=sys.stderr)
            r.raise_for_status()
            data = r.json()
            text = "".join(b.get("text", "") for b in data.get("content", [])
                           if b.get("type") == "text")
            usage = data.get("usage", {})
            if usage:
                print(f"    tokens: {usage.get('input_tokens', '?')} in / "
                      f"{usage.get('output_tokens', '?')} out")
            return parse_json(text)             # None if the reply was unusable
        except (requests.Timeout, requests.ConnectionError) as e:
            if attempt < CLAUDE_ATTEMPTS:
                print(f"  ! Claude network error ({type(e).__name__}), retry "
                      f"{attempt}/{CLAUDE_ATTEMPTS - 1} in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            print(f"  ! Claude call failed: {e}", file=sys.stderr)
            return None
        except Exception as e:
            print(f"  ! Claude call failed: {e}", file=sys.stderr)
            return None
    return None


def parse_json(text):
    """Strip any stray fences and parse. Returns None if unusable."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?", "", text).strip()
    text = re.sub(r"```$", "", text).strip()
    # grab the outermost JSON object if there's leading/trailing junk
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        text = m.group(0)
    try:
        data = json.loads(text)
    except Exception as e:
        print(f"  ! could not parse AI JSON: {e}", file=sys.stderr)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        print("  ! AI JSON missing an 'items' list", file=sys.stderr)
        return None
    return data


def _squash(s):
    """Lowercase and drop spaces/punctuation so '베어 로보틱스' matches '베어로보틱스'
    and 'Chips & Media' matches 'chips and media' style variations."""
    return re.sub(r"[\s·\-\.,&]", "", (s or "").lower())


def watch_terms():
    """Everything that should earn a ★: the watchlist names plus the Korean/other
    spellings in config.WATCHLIST_ALIASES (used for matching only, not searching)."""
    names = [w for w in getattr(config, "WATCHLIST", []) if w.strip()]
    for alts in getattr(config, "WATCHLIST_ALIASES", {}).values():
        names += [a for a in alts if a.strip()]
    return sorted({_squash(n) for n in names if _squash(n)})


def enrich(items, judged):
    """Attach AI category, sector, priority + summaries onto original items."""
    by_cat = {c["key"]: [] for c in config.CATEGORIES}
    valid_cats = set(by_cat.keys())
    sector_meta = {s["key"]: s for s in config.SECTORS}
    watch = watch_terms()
    for j in judged.get("items", []):
        try:
            idx = int(j["i"])
            cat = j.get("category", "other")
            if cat not in valid_cats:
                cat = "other"
            src = items[idx]
        except (KeyError, ValueError, IndexError):
            continue
        sec_key = j.get("sector", "other")
        sec = sector_meta.get(sec_key, sector_meta["other"])
        blob = _squash(f'{src.get("title","")} {j.get("en","")} {j.get("ko","")}')
        starred = any(w in blob for w in watch)
        by_cat[cat].append({
            **src,
            "en": (j.get("en") or "").strip(),
            "ko": (j.get("ko") or "").strip(),
            "sector_key": sec["key"],
            "sector_label": sec["label"],
            "priority": sec["priority"],
            "starred": starred,
            "company": str(j.get("company") or "").strip(),
            **({"us_site": j["us_site"]} if isinstance(j.get("us_site"), bool) else {}),
        })
    return by_cat


# --------------------------------------------------------------------------
# STEP 4 — RENDER
# --------------------------------------------------------------------------
# Items saved before the AI reported "us_site" are judged by their wording.
_US_WORDS = re.compile(r"\bU\.?S\.?(?![a-zA-Z])|\bUnited States\b|\bAmerica\b|미국")
_SITE_WORDS = re.compile(
    r"(?i)\b(plants?|factory|factories|offices?|headquarters|hq|subsidiar\w+|"
    r"facility|facilities|campus|warehouse|logistics cent\w+|r&d cent\w+|hub|base|"
    r"real estate|expan\w+|opens?|opening|enter\w*|entry)\b|법인|공장|사옥|지사|거점|진출|물류센터")


def has_us_site(item):
    """Does the story point to a US site or entity (the kind that needs space)?"""
    if isinstance(item.get("us_site"), bool):
        return item["us_site"]
    blob = f'{item.get("title","")} {item.get("en","")}'
    in_us = bool(_US_WORDS.search(blob)) or bool(market_labels(item))
    return in_us and bool(_SITE_WORDS.search(blob))


_STOP = set("a an and as at by for from in into of on or the to with its new us u s "
            "korea korean south company firm firms startup announces".split())


def _words(item):
    text = (item.get("en") or item.get("title") or "").lower()
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9가-힣]+", text) if w not in _STOP}


# Opening words that are not a company name
_GENERIC = set("korea korean koreans south us the a an new k ai global startup startups "
               "robot robotics semiconductor chip battery bio deeptech seoul busan daegu "
               "incheon gyeonggi chungnam pohang kosdaq kospi nasdaq naver government "
               "venture ventures investment vc humanoid physical fintech beauty tech "
               "over three two four five first medical specialty".split())
# Words too common to show that two headlines describe the same event
_COMMON = set("ai raise secure invest investment fund funding won billion million series "
              "round open store market file list listing kosdaq ipo review expand "
              "expansion enter entry launch partner 1 2 3 4 5".split())


def _lead_name(item):
    """The company name an English headline usually opens with ('' if unclear).
    'AI Korea' and 'AIKorea' give the same key."""
    tokens = re.findall(r"[A-Za-z0-9&]+", item.get("en") or "")
    if not tokens or not tokens[0][0].isupper():
        return ""
    first = tokens[0].lower()
    if first == "ai" and len(tokens) > 1 and tokens[1].lower() == "korea":
        return "aikorea"
    if first in _GENERIC or len(first) < 4:
        return ""
    return first


def _day(item):
    try:
        d = datetime.fromisoformat(item.get("published") or item.get("first_seen") or "")
    except ValueError:
        return None
    return d.date()


def same_story(a, b):
    """True if two saved items report the same company's same event."""
    da, db = _day(a), _day(b)
    if da and db and abs((da - db).days) > getattr(config, "MERGE_DAYS", 7):
        return False
    ca, cb = _squash(a.get("company", "")), _squash(b.get("company", ""))
    if ca and cb:
        # one company can have two events in a week: ask for a telling word too
        own = _words({"en": a.get("company", "")}) | {ca}
        return (ca == cb and bool(_words(a) & _words(b) - _COMMON - own)
                and (a.get("category") == b.get("category")
                     or (has_us_site(a) and has_us_site(b))))
    name = _lead_name(a)
    wa, wb = _words(a), _words(b)
    if name and name == _lead_name(b) and a.get("category") == b.get("category"):
        # same opening name is not enough: two more telling words must match
        if len({w for w in wa & wb if w != name and w not in _COMMON}) >= 2:
            return True
    if wa and wb and len(wa & wb) / len(wa | wb) >= getattr(config, "MERGE_WORD_OVERLAP", 0.5):
        return True
    return similar(title_trigrams(a.get("en", "")), title_trigrams(b.get("en", "")),
                   getattr(config, "DEDUP_SIGNAL_SIMILARITY", 0.5))


def merge_stories(signals):
    """One card per story; the other outlets are listed on it. Display only:
    the archive keeps every item."""
    out = []
    for s in sorted(signals, key=lambda x: x.get("published") or "", reverse=True):
        for kept in out:
            if same_story(kept, s):
                kept["also"].append(s.get("source", ""))
                kept["starred"] = kept.get("starred") or s.get("starred")
                break
        else:
            out.append({**s, "also": []})
    return out


def render_categories(rows_in):
    """Category sections (tech-first, watchlist starred, secondary below a divider)."""
    by_cat = {c["key"]: [] for c in config.CATEGORIES}
    for s in rows_in:
        cat = s.get("category", "other")
        by_cat[cat if cat in by_cat else "other"].append(s)

    sections = []
    for c in config.CATEGORIES:
        rows = by_cat.get(c["key"], [])
        if not rows:
            continue
        starred = [r for r in rows if r.get("starred")]
        rest = [r for r in rows if not r.get("starred")]
        primary = [r for r in rest if r.get("priority") == "primary"]
        secondary = [r for r in rest if r.get("priority") != "primary"]
        for lst in (starred, primary, secondary):
            lst.sort(key=lambda x: x.get("published") or "", reverse=True)

        inner = "".join(render_card(r) for r in starred)
        inner += "".join(render_card(r) for r in primary)
        if secondary:
            if starred or primary:
                inner += '<div class="divider">other sectors</div>'
            inner += "".join(render_card(r) for r in secondary)

        sections.append(f"""
        <section class="cat">
          <h2><span class="emoji">{c['emoji']}</span>{html.escape(c['label'])}
              <span class="count">{len(rows)}</span></h2>
          <div class="cards">{inner}</div>
        </section>""")
    return "\n".join(sections)


def render_sections(signals):
    """Returns (upper, lower, card_count): US site stories first, the rest below."""
    merged = merge_stories(signals)
    if not merged:
        return EMPTY_STATE, "", 0
    upper = render_categories([m for m in merged if has_us_site(m)])
    lower = render_categories([m for m in merged if not has_us_site(m)])
    if not upper:
        upper = '<div class="dart-unavail">No US site news in this window.</div>'
    if lower:
        lower = ('<div class="lower"><div class="lower-head">Lower priority: no US site '
                 'or entity mentioned</div>' + lower + '</div>')
    return upper, lower, len(merged)


def month_bucket(item):
    """Return 'YYYY-MM' for an item, by published date (fallback first_seen)."""
    d = item.get("published") or item.get("first_seen") or ""
    try:
        return datetime.fromisoformat(d).strftime("%Y-%m")
    except ValueError:
        return None


US_TAG_META = {
    "us":      ("🇺🇸", "US-confirmed", "us"),
    "unclear": ("❓", "Unclear", "unclear"),
    "nonus":   ("🌏", "Non-US", "nonus"),
}


def summarize_filings(batch):
    """One readable headline per DART filing, written by the AI from the filing
    text. Returns {rcept_no: {en, ko, country}}. Missing ids are retried next run."""
    out = {}
    for i in range(0, len(batch), 12):
        chunk = batch[i:i + 12]
        docs = "\n\n".join(
            f'### id={b["id"]} | company={b["corp"]} | filing={b["report"]}\n{b["text"]}'
            for b in chunk)
        prompt = f"""You read Korean corporate disclosures (DART) for a commercial real \
estate broker who wants to know what each company is BUILDING, BUYING or SETTING UP.

For each filing below write:
- "en": one plain English headline, max ~18 words: the company (romanized), what it \
is doing (new plant, facility investment, buying shares of / setting up a subsidiary, \
buying land or a building, raising money for ...), WHERE (country, and state/city if \
given), the amount (e.g. ₩45B or $12M) and the purpose if stated. Example: "Hanul \
Precision invests ₩45B in new auto-parts plant in Alabama, US (done 2027)".
- "ko": the same in natural Korean, max ~35 characters.
- "country": where the asset/subsidiary/investment is: "US", "KR" (inside Korea), \
another country's name, or "" if the text does not say.
Use only facts in the text. Do not guess. Return STRICT JSON only:
{{"items":[{{"id":"<id>","en":"...","ko":"...","country":"..."}}]}}

FILINGS:
{docs}
"""
        res = call_claude(prompt)          # already parsed {"items": [...]}, or None
        for it in (res or {}).get("items", []):
            if it.get("id") and it.get("en"):
                out[str(it["id"])] = {"en": it["en"].strip(), "ko": (it.get("ko") or "").strip(),
                                      "country": (it.get("country") or "").strip()}
    return out


def render_dart_card(f):
    tag_emoji, tag_label, tag_cls = US_TAG_META.get(f.get("us_tag", "unclear"),
                                                    US_TAG_META["unclear"])
    corp = html.escape(f.get("corp_name", ""))
    report = html.escape(f.get("report_nm", ""))
    cat = html.escape(f.get("category", ""))
    link = html.escape(f.get("link", "#"))
    dt = html.escape(f.get("rcept_dt", ""))
    en = html.escape(f.get("en") or f'{f.get("corp_name","")} — {f.get("category","")}')
    ko = html.escape(f.get("ko", ""))
    ko_line = f'<div class="ko">{ko}</div>' if ko else ""
    mk = market_labels({"title": "", "en": f.get("en", ""), "ko": f.get("ko", "")})
    mk_attr = html.escape(" ".join(mk))
    mk_chips = "".join(f'<span class="mk">{html.escape(x)}</span>' for x in mk)
    return f"""
      <a class="card dart" data-mk="{mk_attr}" href="{link}" target="_blank" rel="noopener">
        <div class="row">
          <span class="ustag {tag_cls}">{tag_emoji} {tag_label}</span>{mk_chips}
          <span class="en">{en}</span>
        </div>
        {ko_line}
        <div class="meta"><span class="src">DART · {corp}</span><span class="when">{dt}</span><span class="head">{cat} · {report}</span></div>
      </a>"""


def render_dart_section(dart_data):
    if dart_data is None:
        return ('<section class="cat"><h2><span class="emoji">📄</span>DART Filings</h2>'
                '<div class="dart-unavail">DART unavailable — news sections unaffected.</div>'
                '</section>')
    filings = dart_data.get("filings", [])
    if not filings:
        return ('<section class="cat"><h2><span class="emoji">📄</span>DART Filings</h2>'
                '<div class="dart-unavail">No plant, site or subsidiary filings in the last 3 days.</div>'
                '</section>')
    # US first, then unclear; newest first within each
    order = {"us": 0, "unclear": 1}
    filings = sorted(filings, key=lambda x: x.get("rcept_no", ""), reverse=True)
    filings = sorted(filings, key=lambda x: order.get(x.get("us_tag"), 1))
    cards = "".join(render_dart_card(f) for f in filings)
    return f"""
        <section class="cat">
          <h2><span class="emoji">📄</span>DART Filings
              <span class="count">{len(filings)}</span></h2>
          <div class="cards">{cards}</div>
        </section>"""


def render_top_signals(tops):
    if not tops:
        return ""
    rows = []
    for t in tops:
        f = t["filing"]
        corp = html.escape(f.get("corp_name", ""))
        cat = html.escape(f.get("category", ""))
        link = html.escape(f.get("link", "#"))
        fen = html.escape(f.get("en") or f.get("corp_name", ""))
        n = t.get("news") or {}
        nen = html.escape(n.get("en") or n.get("title") or "")
        tag_emoji, tag_label, tag_cls = US_TAG_META.get(f.get("us_tag", "unclear"),
                                                        US_TAG_META["unclear"])
        rows.append(f"""
      <a class="card fire" href="{link}" target="_blank" rel="noopener">
        <div class="row"><span class="star">🔥</span>
          <span class="ustag {tag_cls}">{tag_emoji} {tag_label}</span>
          <span class="en">{fen}</span></div>
        <div class="dart-title">In the news too: {nen}</div>
        <div class="meta"><span class="src">DART · {corp}</span><span class="head">{cat}</span></div>
      </a>""")
    return f"""
        <section class="cat top-signals">
          <h2><span class="emoji">🔥</span>Top Signals
              <span class="count">{len(rows)}</span></h2>
          <div class="cards">{"".join(rows)}</div>
        </section>"""


def render_html(archive, dart_data=None, top_signals=None):
    now = datetime.now(timezone.utc)
    now_local = now.astimezone(DISPLAY_TZ)
    date_str = now_local.strftime("%A, %B %-d, %Y")

    def local_day(a):
        """Calendar day (in the display timezone) an item was first seen."""
        try:
            return datetime.fromisoformat(a.get("first_seen", "")).astimezone(DISPLAY_TZ) \
                .strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            return ""

    # --- Latest tab: everything first seen on the most recent run day ---
    latest_date = max((local_day(a) for a in archive), default="")
    latest = [a for a in archive if local_day(a) == latest_date]

    # --- Month tabs ---
    months = {}
    for a in archive:
        mk = month_bucket(a)
        if mk:
            months.setdefault(mk, []).append(a)
    month_order = sorted(months.keys(), reverse=True)

    # Latest panel = [Top Signals] + US site news + [DART filings] + everything else
    upper, lower, latest_count = render_sections(latest)
    latest_html = render_top_signals(top_signals) + upper \
        + render_dart_section(dart_data) + lower

    # Build tab buttons + panels
    tabs = ['<button class="tab active" data-panel="latest">Latest</button>']
    panels = [f'<div class="panel active" id="panel-latest">{latest_html}</div>']
    for mk in month_order:
        label = datetime.strptime(mk, "%Y-%m").strftime("%b %Y")
        pid = "m" + mk.replace("-", "")
        upper, lower, count = render_sections(months[mk])
        tabs.append(f'<button class="tab" data-panel="{pid}">{html.escape(label)}'
                    f'<span class="tab-count">{count}</span></button>')
        panels.append(f'<div class="panel" id="panel-{pid}">{upper}{lower}</div>')

    mkbar = ""
    if getattr(config, "MARKETS", []):
        mkbar = '<button class="mkbtn on" data-mk="*">All markets</button>' + "".join(
            f'<button class="mkbtn" data-mk="{html.escape(m["label"])}">{html.escape(m["label"])}</button>'
            for m in config.MARKETS)

    return PAGE.format(
        date=html.escape(date_str),
        latest_count=latest_count,
        total=len(archive),
        generated=now_local.strftime("%-I:%M %p %Z"),
        mkbar=mkbar,
        tabs="\n".join(tabs),
        panels="\n".join(panels),
    )


def relative_time(iso_str):
    """Turn an ISO timestamp into 'just now' / '3h ago' / 'yesterday' / 'Sep 7'."""
    if not iso_str:
        return ""
    try:
        then = datetime.fromisoformat(iso_str)
    except ValueError:
        return ""
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - then
    secs = delta.total_seconds()
    if secs < 0:
        return "just now"
    mins = secs / 60
    if mins < 60:
        return "just now" if mins < 5 else f"{int(mins)}m ago"
    hours = mins / 60
    if hours < 24:
        return f"{int(hours)}h ago"
    days = hours / 24
    if days < 2:
        return "yesterday"
    if days < 7:
        return f"{int(days)}d ago"
    return then.strftime("%b %-d")


_MARKET_TERMS = None

def market_labels(item):
    """Which of your markets a story mentions (by keywords; no AI cost)."""
    global _MARKET_TERMS
    if _MARKET_TERMS is None:
        _MARKET_TERMS = [(m["label"], [_squash(t) for t in m.get("terms", [])])
                         for m in getattr(config, "MARKETS", [])]
    blob = _squash(f'{item.get("title","")} {item.get("en","")} {item.get("ko","")}')
    return [lab for lab, terms in _MARKET_TERMS if any(t and t in blob for t in terms)]


def render_card(r):
    en = html.escape(r.get("en", "") or r.get("title", ""))
    ko = html.escape(r.get("ko", ""))
    title = html.escape(r.get("title", ""))
    source = html.escape(r.get("source", ""))
    link = html.escape(r.get("link", "#"))
    sector = html.escape(r.get("sector_label", ""))
    when = html.escape(relative_time(r.get("published", "")))
    is_secondary = r.get("priority") != "primary"
    cls = "card secondary" if is_secondary else "card"
    badge_cls = "badge muted" if is_secondary else "badge"
    ko_line = f'<div class="ko">{ko}</div>' if ko else ""
    also = r.get("also") or []
    also_el = f'<span class="when">+{len(also)} more</span>' if also else ""
    badge = f'<span class="{badge_cls}">{sector}</span>' if sector else ""
    when_el = f'<span class="when">{when}</span>' if when else ""
    star = '<span class="star">★</span>' if r.get("starred") else ""
    card_cls = cls + " starred" if r.get("starred") else cls
    mk = market_labels(r)
    mk_attr = html.escape(" ".join(mk))
    mk_chips = "".join(f'<span class="mk">{html.escape(x)}</span>' for x in mk)
    return f"""
      <a class="{card_cls}" data-mk="{mk_attr}" href="{link}" target="_blank" rel="noopener">
        <div class="row">{star}{badge}{mk_chips}<span class="en">{en}</span></div>
        {ko_line}
        <div class="meta"><span class="src">{source}</span>{when_el}{also_el}<span class="head">{title}</span></div>
      </a>"""


EMPTY_STATE = """
  <div class="empty">
    <div class="empty-mark">—</div>
    <p>No qualifying signals in the last window.</p>
    <p class="empty-sub">The radar ran clean. Check back tomorrow, or widen the queries in config.py.</p>
  </div>"""


# ---- the page shell (design lives here) ----------------------------------
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Korea CRE Radar</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400;9..144,600&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Sans+KR:wght@400;500&display=swap" rel="stylesheet">
<style>
  :root {{
    --ink: #14181f;
    --paper: #fbfaf7;
    --line: #e4e0d8;
    --muted: #6a6f78;
    --accent: #1f5f5b;      /* deep teal — reads as "signal", not decoration */
    --accent-soft: #eaf1f0;
    --flag: #b23a2e;
  }}
  * {{ box-sizing: border-box; }}
  html {{ -webkit-text-size-adjust: 100%; }}
  body {{
    margin: 0; background: var(--paper); color: var(--ink);
    font-family: "IBM Plex Sans", "IBM Plex Sans KR", system-ui, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 760px; margin: 0 auto; padding: 32px 20px 80px; }}

  header {{
    display: flex; align-items: baseline; justify-content: space-between;
    flex-wrap: wrap; gap: 8px 16px;
    border-bottom: 2px solid var(--ink); padding-bottom: 14px; margin-bottom: 4px;
  }}
  h1 {{
    font-family: "Fraunces", Georgia, serif; font-weight: 600;
    font-size: 30px; letter-spacing: -0.01em; margin: 0; line-height: 1.05;
  }}
  h1 .sub {{ display:block; font-family:"IBM Plex Sans"; font-weight:400;
    font-size: 13px; color: var(--muted); letter-spacing: 0; margin-top: 4px; }}
  .stamp {{ text-align: right; font-size: 13px; color: var(--muted); }}
  .stamp .count {{ color: var(--ink); font-weight: 600; }}

  .cat {{ margin-top: 34px; }}
  h2 {{
    display: flex; align-items: center; gap: 10px;
    font-family: "Fraunces", serif; font-weight: 600; font-size: 19px;
    margin: 0 0 12px; padding-bottom: 8px; border-bottom: 1px solid var(--line);
  }}
  h2 .emoji {{ font-size: 17px; }}
  h2 .count {{
    margin-left: auto; font-family: "IBM Plex Sans"; font-size: 12px;
    font-weight: 600; color: var(--accent); background: var(--accent-soft);
    padding: 2px 9px; border-radius: 20px;
  }}

  .cards {{ display: flex; flex-direction: column; }}
  .card {{
    display: block; text-decoration: none; color: inherit;
    padding: 13px 4px 14px; border-bottom: 1px solid var(--line);
    transition: padding-left .12s ease, background .12s ease;
  }}
  .card:hover {{ background: #fff; padding-left: 10px; }}
  .card:focus-visible {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
  .card.secondary {{ opacity: .72; }}
  .card.secondary:hover {{ opacity: 1; }}
  .card.starred {{ opacity: 1; border-left: 2px solid var(--accent);
    padding-left: 10px; margin-left: -12px; }}
  .star {{ flex: none; color: var(--accent); font-size: 13px;
    transform: translateY(-1px); }}
  .ustag {{ flex: none; font-size: 10.5px; font-weight: 600; padding: 1px 7px;
    border-radius: 4px; white-space: nowrap; transform: translateY(-1px); }}
  .ustag.us {{ color: #1f5f5b; background: #e3f2ef; }}
  .ustag.unclear {{ color: var(--muted); background: transparent; border: 1px solid var(--line); }}
  .ustag.nonus {{ color: var(--muted); background: transparent; border: 1px dashed var(--line); }}
  .card.dart .dart-title {{ font-size: 13.5px; color: var(--ink); margin-top: 3px; }}
  .card.dart-dim {{ opacity: .5; }}
  .card.dart-dim:hover {{ opacity: 1; }}
  .dart-sig {{ font-size: 11px; color: var(--muted); margin-top: 3px; }}
  .dart-unavail {{ font-size: 13px; color: var(--muted); padding: 10px 4px; }}
  .card.fire {{ border-left: 2px solid var(--flag); padding-left: 10px; margin-left: -12px; }}
  .top-signals h2 {{ color: var(--flag); }}
  @media (prefers-color-scheme: dark) {{
    .ustag.us {{ color: #7fd6cd; background: #14302d; }}
  }}
  .row {{ display: flex; align-items: baseline; gap: 9px; }}
  .badge {{
    flex: none; font-size: 10.5px; font-weight: 600; letter-spacing: .01em;
    color: var(--accent); background: var(--accent-soft);
    padding: 2px 7px; border-radius: 4px; transform: translateY(-1px);
    white-space: nowrap;
  }}
  .badge.muted {{ color: var(--muted); background: transparent;
    border: 1px solid var(--line); }}
  .divider {{
    font-size: 11px; color: var(--muted); letter-spacing: .06em;
    margin: 14px 0 4px; padding-bottom: 4px;
    display: flex; align-items: center; gap: 10px;
  }}
  .divider::after {{ content: ""; flex: 1; height: 1px; background: var(--line); }}
  .en {{ font-size: 16px; font-weight: 500; line-height: 1.35; }}
  .ko {{ font-family:"IBM Plex Sans KR"; font-size: 14px; color: #3f4a49; margin-top: 2px; }}
  .meta {{
    display: flex; gap: 8px; align-items: baseline; margin-top: 6px;
    font-size: 12px; color: var(--muted);
  }}
  .meta .src {{ color: var(--accent); font-weight: 600; white-space: nowrap; }}
  .meta .when {{ white-space: nowrap; }}
  .meta .when::before {{ content: "·"; margin-right: 8px; opacity: .6; }}
  .meta .head {{
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    opacity: .8;
  }}

  .empty {{ text-align: center; padding: 80px 20px; color: var(--muted); }}
  .empty-mark {{ font-family:"Fraunces",serif; font-size: 48px; color: var(--line); }}
  .empty-sub {{ font-size: 13px; }}

  .tabs {{
    display: flex; gap: 4px; flex-wrap: wrap; margin: 18px 0 4px;
    border-bottom: 1px solid var(--line); padding-bottom: 0;
  }}
  .tab {{
    font-family: inherit; font-size: 13px; font-weight: 500; cursor: pointer;
    color: var(--muted); background: none; border: none;
    padding: 7px 12px 9px; border-bottom: 2px solid transparent;
    margin-bottom: -1px; display: inline-flex; align-items: center; gap: 6px;
  }}
  .tab:hover {{ color: var(--ink); }}
  .tab.active {{ color: var(--accent); border-bottom-color: var(--accent); font-weight: 600; }}
  .tab-count {{
    font-size: 10.5px; font-weight: 600; color: var(--muted);
    background: var(--accent-soft); padding: 1px 6px; border-radius: 10px;
  }}
  .tab.active .tab-count {{ color: var(--accent); }}
  .panel {{ display: none; }}
  .panel.active {{ display: block; }}

  footer {{ margin-top: 48px; padding-top: 16px; border-top: 1px solid var(--line);
    font-size: 12px; color: var(--muted); display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; }}
  a.tune {{ color: var(--accent); text-decoration: none; }}
  a.tune:hover {{ text-decoration: underline; }}
  .footnote {{ max-width: 760px; margin: 10px auto 0; font-size: 11px;
    color: var(--muted); text-align: center; opacity: .8; }}

  .mk {{ flex: none; font-size: 10.5px; font-weight: 600; padding: 1px 6px;
    border-radius: 4px; color: #8a5a00; background: #fbf0d9; white-space: nowrap;
    transform: translateY(-1px); }}
  .mkbar {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 2px; }}
  .mkbtn {{ font: inherit; font-size: 12px; padding: 3px 10px; border-radius: 999px;
    border: 1px solid var(--line); background: transparent; color: var(--muted);
    cursor: pointer; }}
  .mkbtn.on {{ color: #fff; background: var(--accent); border-color: var(--accent); }}
  .card.hide, section.cat.hide, .lower.hide {{ display: none; }}
  .lower {{ margin-top: 56px; border-top: 2px solid var(--line); }}
  .lower-head {{ margin-top: 12px; font-size: 12px; color: var(--muted); }}
  @media (prefers-color-scheme: dark) {{ .mk {{ color:#f0c878; background:#3a2f17; }} }}

  @media (max-width: 480px) {{
    h1 {{ font-size: 25px; }}
    .meta .head {{ display: none; }}
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --ink:#eceae4; --paper:#15171a; --line:#2b2f36; --muted:#9aa0a8;
             --accent:#5fb8b0; --accent-soft:#1c2b2a; --flag:#e0725f; }}
    .card:hover {{ background:#1b1e22; }}
    .ko {{ color:#b9c3c2; }}
  }}
</style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>Korea CRE Radar
        <span class="sub">Korean companies → US expansion · funding · listings</span>
      </h1>
      <div class="stamp">
        <div class="count">{latest_count} latest</div>
        <div>{date}</div>
      </div>
    </header>
    <div class="mkbar" id="mkbar">{mkbar}</div>
    <nav class="tabs">
    {tabs}
    </nav>
    {panels}
    <footer>
      <span>Generated {generated} · {total} archived · Google News + Claude</span>
      <span>Tune what it catches in <span class="tune">config.py</span></span>
    </footer>
    <div class="footnote">📄 DART 주요사항보고 covers <b>listed companies only</b> — unlisted suppliers are not captured here.</div>
  </div>
  <script>
    (function () {{
      var on = {{}};
      function apply() {{
        var keys = Object.keys(on).filter(function (k) {{ return on[k]; }});
        document.querySelectorAll('.card[data-mk]').forEach(function (c) {{
          var mk = (c.getAttribute('data-mk') || '').split(' ');
          var show = !keys.length || keys.some(function (k) {{ return mk.indexOf(k) > -1; }});
          c.classList.toggle('hide', !show);
        }});
        document.querySelectorAll('section.cat').forEach(function (s) {{
          var any = s.querySelector('.card:not(.hide)');
          s.classList.toggle('hide', !any);
        }});
        document.querySelectorAll('.lower').forEach(function (l) {{
          l.classList.toggle('hide', !l.querySelector('.card:not(.hide)'));
        }});
      }}
      document.querySelectorAll('.mkbtn').forEach(function (b) {{
        b.addEventListener('click', function () {{
          var k = b.getAttribute('data-mk');
          if (k === '*') {{ on = {{}}; document.querySelectorAll('.mkbtn').forEach(function (x) {{ x.classList.remove('on'); }}); b.classList.add('on'); }}
          else {{
            on[k] = !on[k]; b.classList.toggle('on', on[k]);
            var all = document.querySelector('.mkbtn[data-mk="*"]');
            if (all) all.classList.toggle('on', !Object.keys(on).some(function (z) {{ return on[z]; }}));
          }}
          apply();
        }});
      }});
    }})();
  </script>
  <script>
    document.querySelectorAll('.tab').forEach(function (t) {{
      t.addEventListener('click', function () {{
        var id = t.getAttribute('data-panel');
        document.querySelectorAll('.tab').forEach(function (x) {{ x.classList.remove('active'); }});
        document.querySelectorAll('.panel').forEach(function (x) {{ x.classList.remove('active'); }});
        t.classList.add('active');
        var p = document.getElementById('panel-' + id);
        if (p) p.classList.add('active');
      }});
    }});
  </script>
</body>
</html>"""


# --------------------------------------------------------------------------
# MAIN
# --------------------------------------------------------------------------
REJECTED_PATH = "logs/rejected.csv"
REJECTED_KEEP_DAYS = 30
REJECTED_FIELDS = ["date", "reason", "title", "source", "link"]


def save_rejected(rows):
    """Append today's dropped headlines, so a missed story can be traced."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=REJECTED_KEEP_DAYS)).strftime("%Y-%m-%d")
    try:
        with open(REJECTED_PATH, encoding="utf-8-sig", newline="") as f:
            old = [r for r in csv.DictReader(f) if r.get("date", "") >= cutoff]
    except FileNotFoundError:
        old = []
    logged = {(r["reason"], r["link"], r["title"]) for r in old}
    for reason, it in rows:
        title = it.get("title", "")
        if title[:1] in "=+-@":              # keep Excel from running it as a formula
            title = "'" + title
        key = (reason, it.get("link", ""), title)
        if key in logged:
            continue
        logged.add(key)
        old.append({"date": today, "reason": reason, "title": title,
                    "source": it.get("source", ""), "link": it.get("link", "")})
    os.makedirs("logs", exist_ok=True)
    with open(REJECTED_PATH, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REJECTED_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(old)
    return len(old)


def process(items, seen, recent=None, rejected=None):
    """Judge items in chunks so the AI's output never truncates on heavy days,
    then merge every chunk into one categorized result.

    `seen` is the 'already looked at' memory (dict of key -> date). A chunk's
    headlines are added to it ONLY if the AI actually answered, so a failed
    call leaves them unseen and they are retried on the next run."""
    by_cat = {c["key"]: [] for c in config.CATEGORIES}
    if not items:
        return by_cat
    chunk_size = 50
    n_chunks = (len(items) + chunk_size - 1) // chunk_size
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    failed = 0
    for ci in range(n_chunks):
        chunk = items[ci * chunk_size:(ci + 1) * chunk_size]
        print(f"  judging chunk {ci + 1}/{n_chunks} ({len(chunk)} items)")
        result = call_claude(build_prompt(chunk, recent))
        if result is None:                    # AI failed: do NOT mark as seen
            failed += 1
            continue
        for it in chunk:
            seen[signal_key(it)] = today
        part = enrich(chunk, result)          # indices are local to this chunk
        if rejected is not None:
            kept = {signal_key(r) for rows in part.values() for r in rows}
            rejected += [("AI filtered out", it) for it in chunk
                         if signal_key(it) not in kept]
        for k, v in part.items():
            by_cat[k].extend(v)
    if failed:
        print(f"  ! {failed}/{n_chunks} chunks failed; they will be retried next run",
              file=sys.stderr)
    return by_cat


ARCHIVE_PATH = "docs/archive.json"


def signal_key(item):
    """Stable identity for cross-day dedup: URL if present, else title."""
    link = (item.get("link") or "").strip()
    if link:
        return "u:" + link
    return "t:" + normalize(item.get("title", ""))[:80]


def load_archive():
    try:
        with open(ARCHIVE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_archive(archive):
    os.makedirs("docs", exist_ok=True)
    with open(ARCHIVE_PATH, "w", encoding="utf-8") as f:
        json.dump(archive, f, ensure_ascii=False, indent=1)


# 'Already looked at' memory: every headline the AI has judged (kept OR dropped),
# so later runs don't pay to judge it again. Entries expire after SEEN_KEEP_DAYS.
SEEN_PATH = "docs/judged.json"
SEEN_KEEP_DAYS = 14


def load_seen():
    try:
        with open(SEEN_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_seen(seen):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SEEN_KEEP_DAYS)).strftime("%Y-%m-%d")
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    os.makedirs("docs", exist_ok=True)
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        json.dump(seen, f, ensure_ascii=False)
    return len(seen)


def flatten(by_cat):
    """Turn the category dict into a flat list, category stamped on each item."""
    out = []
    for cat_key, rows in by_cat.items():
        for r in rows:
            out.append({**r, "category": cat_key})
    return out


def merge_into_archive(archive, todays, now_iso):
    """Append today's new signals; skip any already stored (by signal_key)."""
    seen = {signal_key(a) for a in archive}
    added = 0
    for s in todays:
        k = signal_key(s)
        if k in seen:
            continue
        archive.append({**s, "first_seen": now_iso})
        seen.add(k)
        added += 1
    return added


def main():
    print("Korea CRE Radar — building today's page")
    archive = load_archive()
    seen = load_seen()
    # Anything already saved to the archive also counts as seen, so the first
    # run after this upgrade doesn't re-pay for headlines we already kept.
    known = set(seen) | {signal_key(a) for a in archive}

    raw = fetch_all()
    fresh = [it for it in raw if signal_key(it) not in known]
    print(f"  {len(fresh)} of {len(raw)} raw items are new since last run")
    rejected = []
    items = dedup(fresh, rejected)

    recent = recent_for_prompt(archive)
    print(f"  showing the AI {len(recent)} recent stories to avoid repeats")
    by_cat = process(items, seen, recent, rejected)
    judged_kept = flatten(by_cat)
    todays = dedup_signals(judged_kept)
    n_before = len(todays)
    todays = drop_repeats(todays, archive)
    final = {signal_key(t) for t in todays}
    rejected += [("repeat of a recent story", it) for it in judged_kept
                 if signal_key(it) not in final]
    print(f"  rejected log: {save_rejected(rejected)} headlines in {REJECTED_PATH}")
    print(f"  kept {len(todays)} signals after AI filter + story-dedup "
          f"({n_before - len(todays)} repeats of recent stories dropped)")

    added = merge_into_archive(archive, todays, datetime.now(timezone.utc).isoformat())
    print(f"  archive: +{added} new, {len(archive)} total")
    save_archive(archive)
    print(f"  seen-list: {save_seen(seen)} headlines remembered")

    # --- DART verification layer (fully isolated; never breaks the news page) ---
    dart_data, top_signals = None, None
    try:
        import dart
        dart_data = dart.build_dart_layer("docs/dart_cache.json", days=3,
                                          summarize=summarize_filings)
        print(f"  dart: {dart_data['count']} shown, {dart_data['hidden']} financing/foreign "
              f"filings hidden, {dart_data['summarized']} headlines written, "
              f"{dart_data['fetched_bodies']} bodies fetched")
        # cross-signal: DART company also in recent news within 14 days
        recent_news = [a for a in archive]
        flagged, top_signals = dart.find_double_signals(
            dart_data["filings"], recent_news, days=14)
        if flagged:
            print(f"  dart: {len(flagged)} double-signal companies")
    except Exception as e:
        print(f"  ! DART layer unavailable: {type(e).__name__}: {e}", file=sys.stderr)
        dart_data, top_signals = None, None   # news page still builds

    out_html = render_html(archive, dart_data=dart_data, top_signals=top_signals)
    os.makedirs("docs", exist_ok=True)
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(out_html)
    print("  wrote docs/index.html")


if __name__ == "__main__":
    main()
