#!/usr/bin/env python3
"""
Futures board: the biggest futures (prediction-market events) on Polymarket and Kalshi.

    python futures.py run      one update: read both platforms, rebuild data/board.json
    python futures.py check    call both APIs and print what came back (writes nothing)
    python futures.py demo     write made-up data/board.json so the page can be previewed offline

No API keys: Polymarket's Gamma (markets) and CLOB (price history) APIs and Kalshi's market-data API are public.

What one "future" is: an event. An event holds one or more bets (Polymarket calls them markets and outcomes, Kalshi calls
them markets). The tile shows the 4 bets with the highest chance. A chance is a number from 0 to 100 (percent): the market's last trade,
or the middle of its bid and ask when nothing has traded yet. Kalshi and Polymarket quote it as a price in cents, and 63 cents = 63%.

Each platform's board is the top TOP_N futures by total volume plus the top TOP_N by volume in the last 24 hours (the two lists
overlap, so there are between TOP_N and 2 x TOP_N per platform). Every future carries its rank on each list: "rv" (volume) and "r24"
(24-hour volume); a rank is left out when the future is not in that top TOP_N.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

try:
    from curl_cffi import requests as creq          # Chrome-like TLS fingerprint, only used if a plain request is answered with 403
except Exception:                                    # not installed: plain requests only
    creq = None

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
STATE = ROOT / "state"
BOARD = DATA / "board.json"
HIST = STATE / "history.json"


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


# ---- settings (all can be changed with an environment variable, see the workflow file) ----
TOP_N = env_int("TOP_N", 50)                         # the top TOP_N by volume and the top TOP_N by 24-hour volume are kept, per platform
BETS = 4                                             # bets shown per future
EXCLUDE_GAMES = (os.environ.get("EXCLUDE_GAMES", "1").strip() != "0")   # 1 = leave out sports games (the other sites cover them); 0 = keep them
CHART_BETS = max(0, min(BETS, env_int("CHART_BETS", 2)))   # how many bets get a line on the graph (0 = no graphs, no history calls)
CHART_DAYS = env_int("CHART_DAYS", 30)               # how far back the graph reaches (a young future only goes back to when it came out)
CHART_POINTS = 60                                    # points drawn per line
HIST_REFRESH_MIN = env_int("HIST_REFRESH_MIN", 60)   # all price histories are re-read (and state/history.json saved) about this often; other runs add the live price
INTERVAL_MIN = env_int("INTERVAL_MIN", 15)           # keep equal to the Apps Script trigger interval (only shown on the page)
WORKERS = 8                                          # parallel history calls

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
# Kalshi's docs show two production hosts for the public market data; the first one that answers is used
KALSHI_BASES = [b for b in [os.environ.get("KALSHI_BASE", "").strip().rstrip("/"),
                            "https://api.elections.kalshi.com/trade-api/v2",
                            "https://external-api.kalshi.com/trade-api/v2"] if b]
KS_PAGE = 200                                        # events per Kalshi page (its maximum)
KS_MAX_PAGES = env_int("KS_MAX_PAGES", 80)
KS_BUDGET_SEC = env_int("KS_BUDGET_SEC", 300)        # stop paging after this long and use what was read

UA = {"User-Agent": "futures-board/1.0 (+https://github.com/mzaiger/Futures)", "Accept": "application/json"}
_sess = requests.Session()
_sess.headers.update(UA)
_csess = None


def log(*a) -> None:
    print(*a, flush=True)


# ============================================================ small helpers

def num(x, default=None):
    """Any number-like value (number, text) -> float, else default."""
    try:
        if x is None or x == "" or isinstance(x, bool):
            return default
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def jlist(x) -> list:
    """Polymarket sends some lists as JSON text: '["Yes","No"]'."""
    if isinstance(x, list):
        return x
    if isinstance(x, str):
        try:
            v = json.loads(x)
            return v if isinstance(v, list) else []
        except ValueError:
            return []
    return []


def clean(x) -> str:
    return re.sub(r"\s+", " ", str(x)).strip() if x not in (None, "") else ""


def safe_url(u) -> str:
    u = clean(u)
    return u if re.match(r"^https?://", u, re.I) else ""


def tidy(c: float):
    """A chance in percent (= a price in cents): 0 to 100, one decimal at most, whole numbers without the .0"""
    c = max(0.0, min(100.0, float(c)))
    r = round(c, 1)
    return int(r) if r == int(r) else r


def iso(x):
    """Any ISO-looking date (or epoch seconds / milliseconds) -> 'YYYY-MM-DDTHH:MM:SSZ' in UTC, or None."""
    if x in (None, "", 0):
        return None
    try:
        if isinstance(x, (int, float)):
            t = float(x)
            d = datetime.fromtimestamp(t / 1000.0 if t > 1e11 else t, tz=timezone.utc)
        else:
            s = str(x).strip()
            if re.fullmatch(r"\d{9,13}", s):
                return iso(int(s))
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return None


def epoch(s):
    """'YYYY-MM-DDTHH:MM:SSZ' -> epoch seconds, or None."""
    try:
        return int(datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()) if s else None
    except ValueError:
        return None


def now_iso(t=None) -> str:
    return datetime.fromtimestamp(t if t is not None else time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def get_json(url: str, params=None, tries: int = 3, timeout: int = 40, quiet: bool = False):
    """GET -> parsed JSON, or None. 429 / 5xx wait and retry; a 403 is retried once through Chrome impersonation (curl_cffi) if installed."""
    global _csess
    last = ""
    for n in range(tries):
        try:
            r = _sess.get(url, params=params, timeout=timeout)
            if r.status_code == 403 and creq is not None:
                _csess = _csess or creq.Session(impersonate="chrome")
                r = _csess.get(url, params=params, timeout=timeout, headers=UA)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code} {r.text[:120]!r}"
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(20, 2 * 2 ** n) + random.random())
                continue
            break                                    # 400 / 404 / 422: asking again will not change the answer
        except (requests.RequestException, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(1.5 * (n + 1))
    if not quiet:
        log(f"  ! {url} {params or ''} -> {last}")
    return None


# ============================================================ sports games (left out: the other Trendslope sites already cover them)
# Only single games are dropped: a match-up, its spread / total / player props, a fight, a tennis match. Sports futures stay
# (Super Bowl winner, NBA champion, MVP, Heisman, a golf tournament, a season win total ...).

PM_SPORT_TAGS = {
    "sports", "nfl", "nba", "wnba", "mlb", "nhl", "mls", "ncaa", "college football", "college basketball", "cfb", "cbb", "soccer",
    "football", "basketball", "baseball", "hockey", "tennis", "atp", "wta", "ufc", "mma", "boxing", "golf", "pga", "f1", "formula 1",
    "nascar", "cricket", "ipl", "rugby", "epl", "premier league", "champions league", "la liga", "serie a", "bundesliga", "ligue 1",
    "esports", "counter-strike", "cs2", "league of legends", "dota 2", "valorant", "table tennis", "darts", "snooker", "volleyball",
    "handball", "afl", "nrl", "lacrosse",
}
# "Cowboys vs. Eagles", "Lakers @ Celtics", "Spread: ...", "Moneyline", "Over/Under", "(BO3)", "Game 7"
PM_GAME_TITLE = re.compile(r"\bvs\.?(?=\s|$)|\s@\s|\bmoneyline\b|\bspread\b|\bo/u\b|\bover/under\b|\bhandicap\b|\bBO[1-9]\b|\bgame \d", re.I)

KS_LEAGUES = ("NFL", "NBA", "WNBA", "MLB", "NHL", "MLS", "NCAA", "CFB", "CBB", "EPL", "UCL", "UEL", "LALIGA", "BUNDESLIGA", "SERIEA",
              "LIGUE1", "UFC", "MMA", "ATP", "WTA", "PGA", "LPGA", "F1", "NASCAR", "INDY", "CS2", "CSGO", "LOL", "DOTA", "VALORANT",
              "CRICKET", "IPL", "RUGBY", "AFL", "NRL", "BOXING", "TENNIS", "SOCCER", "KBO", "NPB")
KS_GAME_SERIES = re.compile(r"(GAME|MATCH|FIGHT|BOUT|SPREAD|TOTAL|MENTION|PROP)$")      # KXNFLGAME, KXNBASPREAD, KXATPMATCH ...
KS_GAME_EVENT = re.compile(r"-\d{2}[A-Z]{3}\d{2}[A-Z0-9]{2,}")                          # KXNFLGAME-25DEC08DALPHI: date + the two teams
KS_GAME_TITLE = re.compile(r"\bvs\.?(?=\s|$)|\s@\s|\b[A-Z][A-Za-z.'&-]+(?:\s+[A-Z][A-Za-z.'&-]+)*\s+at\s+[A-Z][A-Za-z]")   # "Dallas at Philadelphia"


def pm_is_game(ev: dict, mk: list, slug: str, title: str) -> bool:
    """Is this Polymarket event one single sports game? Checks, in order: the fields Polymarket sets on game events, its own 'Games' tag,
    then (only for sports-tagged events) a match-up title or a slug ending in the game date."""
    if ev.get("gameId") not in (None, "", 0):
        return True
    for m in mk:
        kind = clean(m.get("sportsMarketType")).lower()        # moneyline, spreads, totals, ...
        if (kind and kind not in ("future", "futures", "outright", "outrights")) or m.get("gameStartTime") or m.get("gameId") not in (None, "", 0):
            return True
    labels = set()
    for t in ev.get("tags") or []:
        if isinstance(t, dict):
            labels |= {clean(t.get("label")).lower(), clean(t.get("slug")).lower()}
    if not labels & PM_SPORT_TAGS:
        return False
    if "games" in labels:
        return True
    return bool(PM_GAME_TITLE.search(title)) or bool(re.search(r"-\d{4}-\d{2}-\d{2}$", slug))


def ks_is_game(ev: dict, series: str, tick: str, title: str) -> bool:
    """Is this Kalshi event one single sports game (or a prop / spread / total of one)?"""
    core = series.upper()
    core = core[2:] if core.startswith("KX") else core
    if not ("sport" in clean(ev.get("category")).lower() or core.startswith(KS_LEAGUES)):
        return False
    return bool(KS_GAME_SERIES.search(core) or KS_GAME_EVENT.search(tick.upper()) or KS_GAME_TITLE.search(title))


# ============================================================ Polymarket

PM_IGNORE_TAGS = {"all", "featured", "hide from new", "recurring", "parent for derivative", "pinned"}


def sorted_desc(rows: list, key: str) -> bool:
    """Did the API really sort these rows by `key`, biggest first? (A sort field it does not know is silently ignored.)"""
    vals = [num(r.get(key)) for r in rows if isinstance(r, dict)]
    vals = [v for v in vals if v is not None]
    if len(vals) < 5:
        return False
    ok = sum(1 for a, b in zip(vals, vals[1:]) if a >= b)
    return ok >= 0.9 * (len(vals) - 1)


def pm_page(extra: dict, offset: int):
    p = {"active": "true", "closed": "false", "limit": 100, "offset": offset, **extra}
    d = get_json(f"{GAMMA}/events", p, quiet=True)
    return d if isinstance(d, list) else None


def pm_sorted(field: str):
    """Open Polymarket events sorted by `field` ("volume" = all time, "volume24hr" = last 24 hours), biggest first, 100 per page. Pages are
    read until there are enough events that are not sports games. None when Polymarket's answer does not look sorted."""
    need = TOP_N + 15                                # usable events wanted: a few spares, some events have no live bet
    alts = {"volume": ["volume", "volumeNum", "volume_num"], "volume24hr": ["volume24hr", "volume_24hr"]}[field]
    for order in alts:
        d = pm_page({"order": order, "ascending": "false"}, 0)
        if not d or not sorted_desc(d, field):
            log(f"  Polymarket did not sort by '{order}'" + (" (no answer)" if not d else ""))
            continue
        got, off = list(d), 100
        while len(d) == 100 and sum(1 for ev in got if pm_build(ev)) < need and off < 2000:
            d = pm_page({"order": order, "ascending": "false"}, off)
            if not d:
                break
            got += d
            off += 100
        return got
    return None


def pm_unsorted() -> list:
    """Last resort: read the open events as they come (up to 2,000, Polymarket's paging limit); the ranking step sorts them."""
    log("  reading the open Polymarket events and sorting here")
    got: list = []
    for off in range(0, 2000, 100):
        d = pm_page({}, off)
        if not d:
            break
        got += d
        if len(d) < 100:
            break
    return got


def pm_events() -> list:
    """The pool of Polymarket events: the biggest by total volume and the biggest by 24-hour volume, merged."""
    out, seen = [], set()
    unsorted = None
    for field in ("volume", "volume24hr"):
        rows = pm_sorted(field)
        if rows is None:
            unsorted = unsorted if unsorted is not None else pm_unsorted()
            rows = unsorted
        for ev in rows:
            k = ev.get("id") or ev.get("slug")
            if k not in seen:
                seen.add(k)
                out.append(ev)
    return out


def pm_build(ev, stats=None):
    """One Gamma event -> a board item (or None when it has nothing to show). `_spec` (how to read each bet's price history) is internal."""
    if not isinstance(ev, dict) or ev.get("closed") or ev.get("active") is False:
        return None
    slug = clean(ev.get("slug"))
    mk = [m for m in ev.get("markets") or [] if isinstance(m, dict)]
    live = [m for m in mk if not m.get("closed") and m.get("active") is not False]
    if not slug or not live:
        return None
    title = clean(ev.get("title"))
    if EXCLUDE_GAMES and pm_is_game(ev, mk, slug, title):
        if stats is not None:
            stats["games"] = stats.get("games", 0) + 1
        return None
    cand = []                                        # (label, cents, volume, token)
    if len(live) == 1:                               # one question: its outcomes are the bets (Yes / No, or two teams ...)
        m = live[0]
        outs, prs, toks = jlist(m.get("outcomes")), jlist(m.get("outcomePrices")), jlist(m.get("clobTokenIds"))
        for i, o in enumerate(outs):
            p = num(prs[i]) if i < len(prs) else None
            if p is not None:
                cand.append((clean(o) or f"Outcome {i + 1}", p * 100.0, 0.0, str(toks[i]) if i < len(toks) else None))
        title = title or clean(m.get("question"))
    else:                                            # several questions: each one is a bet, priced by its Yes
        for m in live:
            outs = [str(o).lower() for o in jlist(m.get("outcomes"))]
            idx = outs.index("yes") if "yes" in outs else 0
            prs, toks = jlist(m.get("outcomePrices")), jlist(m.get("clobTokenIds"))
            p = num(prs[idx]) if idx < len(prs) else None
            if p is None:
                p = num(m.get("lastTradePrice"))
            if p is None:
                continue
            label = clean(m.get("groupItemTitle")) or clean(m.get("question"))
            vol = num(m.get("volumeNum"), num(m.get("volume"), 0.0)) or 0.0
            cand.append((label, p * 100.0, vol, str(toks[idx]) if idx < len(toks) else None))
    if not cand:
        return None
    cand.sort(key=lambda c: (-c[1], -c[2]))
    top = cand[:BETS]
    v = num(ev.get("volume"))
    if v is None:
        v = sum(num(m.get("volumeNum"), num(m.get("volume"), 0.0)) or 0.0 for m in mk)
    v24 = num(ev.get("volume24hr"))
    if v24 is None:
        v24 = sum(num(m.get("volume24hr"), 0.0) or 0.0 for m in mk)
    starts = [iso(m.get("startDate")) for m in mk]
    ends = [iso(m.get("endDate")) for m in live]
    born = iso(ev.get("creationDate")) or iso(ev.get("startDate")) or min([s for s in starts if s], default=None)
    due = iso(ev.get("endDate")) or max([e for e in ends if e], default=None)
    tags = [clean(t.get("label")) for t in ev.get("tags") or [] if isinstance(t, dict)]
    return {
        "id": "pm:" + slug, "p": "polymarket", "t": title or slug.replace("-", " "),
        "cat": next((t for t in tags if t and t.lower() not in PM_IGNORE_TAGS), ""),
        "nb": len(cand), "bets": [{"l": c[0], "p": tidy(c[1])} for c in top],
        "v": round(v), "v24": round(v24), "born": born, "due": due,
        "url": "https://polymarket.com/event/" + slug, "img": safe_url(ev.get("image") or ev.get("icon")),
        "_spec": [("pm", c[3]) if c[3] else None for c in top],
    }


def pm_history(token: str):
    """A Polymarket bet's price history (CLOB prices-history), [(epoch, cents)]. The API insists on a minimum 'fidelity' that
    grows with the range, so several ranges are tried, longest useful one first."""
    for interval, fid in (("1m", 60), ("1w", 30), ("max", 720)):
        d = get_json(f"{CLOB}/prices-history", {"market": token, "interval": interval, "fidelity": fid}, tries=2, quiet=True)
        h = d.get("history") if isinstance(d, dict) else None
        pts = []
        for x in h or []:
            t, p = (num(x.get("t")), num(x.get("p"))) if isinstance(x, dict) else (None, None)
            if t is not None and p is not None:
                pts.append((int(t), p * 100.0))
        if len(pts) >= 2:
            return pts
    return None


# ============================================================ Kalshi

_ks_base = None


def ks_get(path: str, params=None, quiet: bool = False):
    """GET on the Kalshi API; remembers which host answered and falls back to the other one."""
    global _ks_base
    order = ([_ks_base] if _ks_base else []) + [b for b in KALSHI_BASES if b != _ks_base]
    for b in order:
        d = get_json(b + path, params, tries=3, quiet=quiet)
        if d is not None:
            _ks_base = b
            return d
    return None


def kc(m: dict, name: str):
    """A Kalshi price in cents. Newer replies carry '<name>_dollars' (text like "0.5600"); older ones whole cents in '<name>'."""
    v = num(m.get(name + "_dollars"))
    if v is not None:
        return v * 100.0
    v = num(m.get(name))
    if v is None:
        return None
    if str(m.get("response_price_units", "")).lower() in ("usd", "dollars"):
        v *= 100.0
    return v


def kn(m: dict, name: str) -> float:
    """A Kalshi count (volume ...): '<name>_fp' (fixed-point text) if present, else '<name>'."""
    v = num(m.get(name + "_fp"))
    if v is None:
        v = num(m.get(name))
    return v or 0.0


def ks_price(m: dict):
    """The market's chance in percent: its last trade, else the middle of the bid and ask."""
    last = kc(m, "last_price")
    if last:                                          # 0 / None = nothing has traded yet
        return max(0.0, min(100.0, last))
    bid, ask = kc(m, "yes_bid"), kc(m, "yes_ask")
    if bid is not None and ask is not None and ask > 0:
        return (bid + ask) / 2.0
    return ask or bid


def ks_events() -> list:
    """Every open Kalshi event with its markets. The API cannot sort, so all of them are read (about 20-30 pages), then ranked here."""
    out: list = []
    cursor = None
    t0 = time.time()
    limit = KS_PAGE
    for n in range(KS_MAX_PAGES):
        p = {"status": "open", "with_nested_markets": "true", "limit": limit}
        if cursor:
            p["cursor"] = cursor
        d = ks_get("/events", p, quiet=(n == 0 and limit == KS_PAGE))
        if d is None and n == 0 and limit > 100:     # some servers cap the page size lower: try again with 100
            limit = 100
            d = ks_get("/events", {**p, "limit": limit})
        if not isinstance(d, dict):
            break
        evs = [e for e in d.get("events") or [] if isinstance(e, dict)]
        out += evs
        nxt = d.get("cursor") or None
        if not evs or not nxt or nxt == cursor:
            break
        cursor = nxt
        if time.time() - t0 > KS_BUDGET_SEC:
            log(f"  Kalshi: stopped paging after {KS_BUDGET_SEC}s ({len(out)} events read)")
            break
    return out


def ks_build(ev, stats=None):
    """One Kalshi event -> a board item (or None). `_spec` is internal (how to read each bet's price history)."""
    tick = clean(ev.get("event_ticker"))
    if not tick or tick.upper().startswith("KXMVE"):  # KXMVE... = multivariate (combo) events, not a future
        return None
    allm = [m for m in ev.get("markets") or [] if isinstance(m, dict)]
    mk = [m for m in allm if str(m.get("status") or "active").lower() in ("active", "open")]
    if not mk:
        return None
    series = clean(ev.get("series_ticker")) or tick.split("-")[0]
    title = clean(ev.get("title")) or clean(mk[0].get("title")) or tick
    if EXCLUDE_GAMES and ks_is_game(ev, series, tick, title):
        if stats is not None:
            stats["games"] = stats.get("games", 0) + 1
        return None
    cand = []                                         # (label, cents, volume, spec)
    if len(mk) == 1:                                  # one question: the bets are Yes and No
        m = mk[0]
        p = ks_price(m)
        if p is None:
            return None
        spec = ("ks", series, clean(m.get("ticker"))) if clean(m.get("ticker")) else None
        cand = [("Yes", p, kn(m, "volume"), spec), ("No", 100.0 - p, kn(m, "volume"), None)]
    else:                                             # several questions: each is a bet, priced by its Yes
        for m in mk:
            p = ks_price(m)
            if p is None:
                continue
            label = clean(m.get("yes_sub_title")) or clean(m.get("subtitle")) or clean(m.get("title")) or clean(m.get("ticker"))
            spec = ("ks", series, clean(m.get("ticker"))) if clean(m.get("ticker")) else None
            cand.append((label, p, kn(m, "volume"), spec))
    if not cand:
        return None
    cand.sort(key=lambda c: (-c[1], -c[2]))
    top = cand[:BETS]
    shown = {c[3][2] for c in top if c[3]}
    closes = [iso(m.get("close_time") or m.get("expected_expiration_time") or m.get("expiration_time"))
              for m in mk if not shown or clean(m.get("ticker")) in shown or len(mk) == 1]
    opens = [iso(m.get("open_time") or m.get("created_time")) for m in allm]
    return {
        "id": "ks:" + tick, "p": "kalshi", "t": title, "cat": clean(ev.get("category")),
        "nb": len(mk) if len(mk) > 1 else 2, "bets": [{"l": c[0], "p": tidy(c[1])} for c in top],
        "v": round(sum(kn(m, "volume") for m in allm)), "v24": round(sum(kn(m, "volume_24h") for m in mk)),
        "born": min([o for o in opens if o], default=None), "due": max([c for c in closes if c], default=None),
        "url": "https://kalshi.com/markets/" + series.lower(), "img": "",
        "_spec": [c[3] for c in top],
    }


def ks_history(series: str, ticker: str):
    """A Kalshi market's price history (hourly candlesticks), [(epoch, cents)]."""
    end = int(time.time())
    d = ks_get(f"/series/{series}/markets/{ticker}/candlesticks",
               {"start_ts": end - CHART_DAYS * 86400, "end_ts": end, "period_interval": 60}, quiet=True)
    cs = d.get("candlesticks") if isinstance(d, dict) else None
    pts, last = [], None
    for c in cs or []:
        if not isinstance(c, dict):
            continue
        t = num(c.get("end_period_ts"))
        pr = c.get("price") if isinstance(c.get("price"), dict) else {}
        p = kc(pr, "close")
        if p is None:
            p = kc(pr, "previous")
        if p is None:                                 # no trade in that hour: the middle of the closing bid and ask
            b = kc(c.get("yes_bid") or {}, "close") if isinstance(c.get("yes_bid"), dict) else None
            a = kc(c.get("yes_ask") or {}, "close") if isinstance(c.get("yes_ask"), dict) else None
            p = (b + a) / 2.0 if b is not None and a is not None else last
        if t is None or p is None:
            continue
        last = p
        pts.append((int(t), p))
    return pts if len(pts) >= 2 else None


# ============================================================ graphs: history cache + resampling

def thin(pts: list, n: int = 64) -> list:
    """At most n points, evenly picked, the newest one always kept. Prices in cents, one decimal."""
    pts = sorted([int(t), round(float(p), 1)] for t, p in pts)
    if len(pts) > n:
        step = (len(pts) - 1) / (n - 1)
        pts = [pts[round(i * step)] for i in range(n)]
    return pts


def resample(pts: list, t0: int, t1: int, n: int = CHART_POINTS) -> list:
    """Step-function resampling to n evenly spaced times between t0 and t1. None before the first known price."""
    pts = sorted(pts)
    out, j, cur = [], 0, None
    for k in range(n):
        t = t0 + (t1 - t0) * k / (n - 1)
        while j < len(pts) and pts[j][0] <= t:
            cur = pts[j][1]
            j += 1
        out.append(None if cur is None else tidy(cur))
    return out


class History:
    """Price history per bet, kept in state/history.json. About once an hour (the 'refresh' run) every bet's history is read from the API
    and the file is saved. The runs in between draw the graph from that file plus the live price, and write nothing, so the repo is not
    changed by a big file every 15 minutes. A bet that is new to the board has no history yet and is read at once. When the API does
    not answer, the live price of each refresh run is added to the saved points, so a graph still builds up by itself."""

    def __init__(self, cache: dict, now: int):
        self.cache, self.now = cache, now
        saved = (cache.get("_saved") or {}).get("f", 0)
        self.refresh = now - saved >= HIST_REFRESH_MIN * 60 - 300
        self.lock = threading.Lock()
        self.fails = {"polymarket": 0, "kalshi": 0}
        self.oks = {"polymarket": 0, "kalshi": 0}
        self.used: set = set()

    def tripped(self, plat: str) -> bool:           # the first 6 calls of a platform all failed: do not try the other 90
        return self.oks[plat] == 0 and self.fails[plat] >= 6

    def points(self, plat: str, key: str, fetch, live):
        now = self.now
        ent = self.cache.get(key)
        if (ent is None or self.refresh) and not self.tripped(plat):
            pts = None
            try:
                pts = fetch()
            except Exception as e:                  # one bad market must not stop the run
                log(f"  ! history {key}: {type(e).__name__}: {e}")
            with self.lock:
                self.oks[plat] += 1 if pts else 0
                self.fails[plat] += 0 if pts else 1
            if pts:
                ent = {"pts": thin(pts)}
        pts = list((ent or {}).get("pts") or [])
        if live is not None and (not pts or now - pts[-1][0] >= 600):
            pts.append([now, round(float(live), 1)])
        pts = [p for p in pts if p[0] >= now - CHART_DAYS * 86400 - 3600][-300:]
        with self.lock:
            self.cache[key] = {"pts": pts}
            self.used.add(key)
        return pts

    def save(self) -> None:
        keep = {k: v for k, v in self.cache.items() if k in self.used}
        keep["_saved"] = {"f": self.now}
        save_json(HIST, keep)


def make_chart(item: dict, hist: History, now: int):
    """The graph of one future: its first CHART_BETS bets as lines, 'CHART_POINTS' evenly spaced prices each."""
    if CHART_BETS <= 0:
        return None
    born = epoch(item.get("born")) or 0
    t1 = now
    t0 = min(max(now - CHART_DAYS * 86400, born), now - 3 * 3600)
    series = []
    for bi, spec in enumerate(item["_spec"][:CHART_BETS]):
        if not spec:
            continue
        live = item["bets"][bi]["p"]
        if spec[0] == "pm":
            plat, key, fetch = "polymarket", "pm:" + spec[1], (lambda tok=spec[1]: pm_history(tok))
        else:
            plat, key, fetch = "kalshi", "ks:" + spec[2], (lambda s=spec[1], t=spec[2]: ks_history(s, t))
        vals = resample(hist.points(plat, key, fetch, live), t0, t1)
        if sum(v is not None for v in vals) >= 3:
            series.append({"i": bi, "p": vals})
    return {"t0": t0, "t1": t1, "s": series} if series else None


# ============================================================ ranking + the run

def select(items: list) -> list:
    """Rank the pool by total volume and by 24-hour volume and keep every future that is in the top TOP_N of either list. A rank
    is only stored when it is within TOP_N: further down it would not be exact (Polymarket is read only as deep as needed)."""
    def ranks(key: str, other: str) -> dict:
        order = sorted((x for x in items if (x.get(key) or 0) > 0), key=lambda x: (-x[key], -(x.get(other) or 0), x["id"]))
        return {x["id"]: i for i, x in enumerate(order, 1)}

    rv, r24 = ranks("v", "v24"), ranks("v24", "v")
    keep = []
    for x in items:
        a, b = rv.get(x["id"], 10 ** 9), r24.get(x["id"], 10 ** 9)
        if a <= TOP_N or b <= TOP_N:
            if a <= TOP_N:
                x["rv"] = a
            if b <= TOP_N:
                x["r24"] = b
            keep.append(x)
    keep.sort(key=lambda x: (x.get("rv") or 10 ** 6, x.get("r24") or 10 ** 6, x["id"]))
    return keep


def collect(name: str, fetch, build) -> list | None:
    """Read one platform. -> the selected futures with their ranks (not yet charted), or None when nothing usable came back."""
    log(f"{name}: reading ...")
    t0 = time.time()
    raw = fetch()
    items, seen, stats = [], set(), {"games": 0}
    for ev in raw:
        it = build(ev, stats)
        if it and it["id"] not in seen:
            seen.add(it["id"])
            items.append(it)
    log(f"{name}: {len(raw)} events read, {len(items)} usable, {stats['games']} sports games left out, in {time.time() - t0:.0f}s")
    if not items:
        return None
    return select(items)


def run() -> int:
    now = int(time.time())
    old = load_json(BOARD) or {}
    hist = History(load_json(HIST) or {}, now)
    results = {}
    for name, fetch, build in (("polymarket", pm_events, pm_build), ("kalshi", ks_events, ks_build)):
        try:
            results[name] = collect(name, fetch, build)
        except Exception as e:                        # one platform failing must not take the other one down
            log(f"{name}: FAILED {type(e).__name__}: {e}")
            results[name] = None

    # graphs: price history for the first bets of every future (in parallel)
    todo = [it for items in results.values() for it in (items or [])]

    def chart(it):
        try:
            it["ch"] = make_chart(it, hist, now)
        except Exception as e:
            log(f"  ! chart {it['id']}: {type(e).__name__}: {e}")
            it["ch"] = None

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(chart, todo))
    for name in ("polymarket", "kalshi"):
        n = sum(1 for it in results[name] or [] if it.get("ch"))
        log(f"{name}: {n} graphs, history calls ok {hist.oks[name]} / failed {hist.fails[name]}"
            + (" (API not answering, using the live prices collected so far)" if hist.tripped(name) else ""))

    futures, sources = [], {}
    for name in ("polymarket", "kalshi"):
        items = results[name]
        if items:
            for it in items:
                it.pop("_spec", None)
                if not it.get("ch"):
                    it.pop("ch", None)
                if not it.get("img"):
                    it.pop("img", None)
                if not it.get("cat"):
                    it.pop("cat", None)
            futures += items
            sources[name] = {"ok": True, "asof": now_iso(now), "n": len(items)}
        else:                                         # keep the last good list rather than an empty column
            prev = [x for x in old.get("futures", []) if x.get("p") == name]
            futures += prev
            sources[name] = {"ok": False, "asof": (old.get("sources", {}).get(name) or {}).get("asof"), "n": len(prev)}
            log(f"{name}: no data this run, keeping the previous {len(prev)} futures")
    if not futures:
        log("Nothing to write.")
        return 1
    board = {"updated": now_iso(now), "interval": INTERVAL_MIN, "top": TOP_N,
             "chart_days": CHART_DAYS, "chart_bets": CHART_BETS, "sources": sources, "futures": futures}
    save_json(BOARD, board)
    if hist.refresh:                                  # the hourly run saves the histories; the others leave the file alone
        hist.save()
    log(f"Wrote {BOARD.name}: {len(futures)} futures ({BOARD.stat().st_size // 1024} KB)")
    return 0


# ============================================================ check (no writes)

def check() -> int:
    ok = True
    for name, fetch, build, hf in (
        ("Polymarket", pm_events, pm_build, lambda it: pm_history(it["_spec"][0][1]) if it["_spec"] and it["_spec"][0] else None),
        ("Kalshi", ks_events, ks_build, lambda it: ks_history(it["_spec"][0][1], it["_spec"][0][2]) if it["_spec"] and it["_spec"][0] else None),
    ):
        log(f"=== {name}")
        try:
            items = collect(name, fetch, build)
        except Exception as e:
            log(f"  FAILED {type(e).__name__}: {e}")
            ok = False
            continue
        if not items:
            log("  nothing usable came back")
            ok = False
            continue
        log(f"  {len(items)} futures kept: {sum(1 for x in items if x.get('rv'))} in the top {TOP_N} by volume, {sum(1 for x in items if x.get('r24'))} in the top {TOP_N} by 24-hour volume")
        shown = sorted([x for x in items if x.get("rv")], key=lambda x: x["rv"])[:3] + sorted([x for x in items if x.get("r24")], key=lambda x: x["r24"])[:3]
        for it in shown:
            bets = " | ".join(f"{b['l'][:28]} {b['p']}%" for b in it["bets"])
            log(f"  volume #{it.get('rv', '-')}, 24h #{it.get('r24', '-')}: {it['t'][:70]}\n      volume {it['v']:,} (24h {it['v24']:,}), {it['nb']} bets, came out {it['born']}, due {it['due']}\n      {bets}\n      {it['url']}")
        try:
            pts = hf(shown[0])
            log(f"  chance history of the first bet of the first future above: " + (f"{len(pts)} points, newest {pts[-1][1]:.1f}%" if pts else "NOTHING (graphs will build up from live prices instead)"))
        except Exception as e:
            log(f"  chance history: FAILED {type(e).__name__}: {e}")
    return 0 if ok else 1


# ============================================================ demo (made-up data for previewing the page)

DEMO_TITLES = [
    ("Who will win the 2028 US presidential election?", "Politics", ["J.D. Vance", "Gavin Newsom", "Alexandria Ocasio-Cortez", "Josh Shapiro", "Pete Buttigieg"]),
    ("Fed decision at the December meeting", "Economics", ["Hold rates", "Cut 25 bps", "Cut 50 bps", "Hike 25 bps"]),
    ("Bitcoin price at the end of 2026", "Crypto", ["$100,000 or above", "$125,000 or above", "$150,000 or above", "$200,000 or above"]),
    ("Which party will win the House in 2026?", "Politics", ["Democratic", "Republican"]),
    ("Super Bowl LXI winner", "Sports", ["Kansas City Chiefs", "Philadelphia Eagles", "Buffalo Bills", "Detroit Lions", "Baltimore Ravens"]),
    ("NBA champion 2027", "Sports", ["Oklahoma City Thunder", "Boston Celtics", "Denver Nuggets", "New York Knicks"]),
    ("Will the US enter a recession in 2027?", "Economics", ["Yes", "No"]),
    ("US CPI inflation for January 2027", "Economics", ["Above 3.0%", "Above 3.2%", "Above 3.4%", "Above 3.6%"]),
    ("Next UK prime minister", "Politics", ["Kemi Badenoch", "Wes Streeting", "Andy Burnham", "Nigel Farage"]),
    ("Best Picture winner at the 2027 Oscars", "Culture", ["One Battle After Another", "Sinners", "Hamnet", "Marty Supreme"]),
    ("Will a human land on Mars before 2035?", "Science", ["Yes", "No"]),
    ("Highest temperature in NYC next Friday", "Climate", ["44° to 45°", "46° to 47°", "42° to 43°", "48° to 49°"]),
    ("Number of Fed rate cuts in 2027", "Economics", ["2 cuts", "1 cut", "3 cuts", "0 cuts"]),
    ("Next Apple product launch", "Tech", ["iPhone Fold", "Vision Air", "Smart Home Hub", "AirTag 3"]),
    ("Ethereum price on December 31", "Crypto", ["$3,000 or above", "$4,000 or above", "$5,000 or above", "$6,000 or above"]),
]


def demo() -> int:
    rnd = random.Random(7)
    now = int(time.time())
    futures = []
    pool = TOP_N + TOP_N // 2                         # futures per platform: the top TOP_N by volume + 24-hour leaders that are not among them
    for plat in ("polymarket", "kalshi"):
        ids = list(range(1, pool + 1))
        hot = set(rnd.sample(ids[:TOP_N], TOP_N * 2 // 3)) | set(ids[TOP_N:])      # which futures are in the top TOP_N by 24-hour volume
        hot_order = sorted(hot, key=lambda i: rnd.random())
        r24 = {i: n for n, i in enumerate(hot_order[:TOP_N], 1)}
        for i in ids:
            t, cat, labels = DEMO_TITLES[(i - 1 + (0 if plat == "polymarket" else 5)) % len(DEMO_TITLES)]
            raw = sorted((rnd.uniform(4, 70) for _ in range(len(labels))), reverse=True)
            tot = sum(raw)
            ps = [r / tot * rnd.uniform(88, 104) for r in raw] if len(labels) > 2 else [rnd.uniform(15, 85), 0]
            if len(labels) <= 2:
                ps[1] = 100 - ps[0]
            bets = [{"l": labels[k], "p": tidy(ps[k])} for k in range(min(BETS, len(labels)))]
            born = now - rnd.randint(2, 400) * 86400
            unit = 1 if plat == "polymarket" else 2.2
            vol = int((3_000_000 / i ** 0.9) * rnd.uniform(0.9, 1.1) * unit)
            v24 = int((90_000 / r24[i] ** 0.8) * rnd.uniform(0.9, 1.1) * unit) if i in r24 else int(rnd.uniform(500, 8000))
            s = []
            for k in range(min(CHART_BETS, len(bets))):
                v, vals = bets[k]["p"], []
                for _ in range(CHART_POINTS):
                    v = max(1, min(99, v + rnd.uniform(-3.2, 3.2)))
                    vals.append(tidy(v))
                vals[-1] = bets[k]["p"]
                s.append({"i": k, "p": vals})
            it = {"id": f"{'pm' if plat == 'polymarket' else 'ks'}:demo-{i}", "p": plat,
                  "t": t if i <= len(DEMO_TITLES) else f"{t} (#{i})", "cat": cat, "nb": max(len(labels), 2) + rnd.randint(0, 9),
                  "bets": bets, "v": vol, "v24": v24, "born": now_iso(born), "due": now_iso(now + rnd.randint(-2, 600) * 86400),
                  "url": "https://polymarket.com/" if plat == "polymarket" else "https://kalshi.com/",
                  "ch": {"t0": max(now - CHART_DAYS * 86400, born), "t1": now, "s": s}}
            if i <= TOP_N:
                it["rv"] = i
            if i in r24:
                it["r24"] = r24[i]
            if i % 7 == 0:
                it.pop("ch")                          # shows the no-graph look
            futures.append(it)
    board = {"updated": now_iso(now), "interval": INTERVAL_MIN, "top": TOP_N, "chart_days": CHART_DAYS, "chart_bets": CHART_BETS, "demo": True,
             "sources": {"polymarket": {"ok": True, "asof": now_iso(now), "n": pool}, "kalshi": {"ok": True, "asof": now_iso(now), "n": pool}},
             "futures": futures}
    save_json(BOARD, board)
    log(f"Wrote made-up {BOARD}. Delete it (or run the workflow) before the real site goes live.")
    return 0


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        return run()
    if cmd == "check":
        return check()
    if cmd == "demo":
        return demo()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
