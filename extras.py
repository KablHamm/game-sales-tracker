"""Extra information gathered by the price check (all from public, no-login sources):

- Game Pass:   which of your games are included with Xbox / PC Game Pass or EA Play (Microsoft's public lists)
- Best ever:   each game's all-time lowest discount (CheapShark, a free public deals database)
- Free games:  current PC game giveaways on Steam, Epic and GOG (GamerPower's public feed)
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

UA = {"User-Agent": "WishlistApp/1.0 (personal game price tracker)"}
last_error = None  # most recent lookup problem, for the check log
CHEAPSHARK = "https://www.cheapshark.com/api/1.0"
LOWS_PER_RUN = 40          # games looked up per check
LOWS_REFRESH_DAYS = 7

# Microsoft's public Game Pass catalogue lists (the ones xbox.com's Game Pass pages use)
GAMEPASS_LISTS = {"console": "f6f1f99f-9b49-4ccd-b3bf-4d9767a77f5e",
                  "pc": "fdd9e2a7-0fee-49f6-ad69-4354098401ff",
                  "ea": "b8900d09-a491-44cc-916e-32b5acae621b"}


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


_last_cs = 0.0


def _cs_get(url):
    """CheapShark asks clients to go easy: space requests out (it answers 429 when busy)."""
    global _last_cs
    wait = 1.5 - (time.time() - _last_cs)
    if wait > 0:
        time.sleep(wait)
    _last_cs = time.time()
    return _get(url)


# ------------------------------------------------------------------ Game Pass
def gamepass_catalog(country="GB"):
    """{"console": {product ids}, "pc": {...}, "ea": {...}}"""
    out = {}
    for name, sigl in GAMEPASS_LISTS.items():
        data = _get(f"https://catalog.gamepass.com/sigls/v2?id={sigl}&language=en-gb&market={country}")
        out[name] = {x["id"].upper() for x in data if "id" in x}
    return out


def gamepass_for(g, catalog):
    """Which Game Pass tiers include this game, via its own Xbox id or its matched Xbox version."""
    ids = set()
    if g.get("store") == "xbox" and g.get("store_id"):
        ids.add(g["store_id"].upper())
    alt = (g.get("alts") or {}).get("xbox")
    if alt and alt.get("store_id"):
        ids.add(alt["store_id"].upper())
    return [tier for tier in ("console", "pc", "ea") if ids & catalog.get(tier, set())]


# ------------------------------------------------------------------ all-time lows
def _norm(t):
    t = re.sub(r"[™®©]", "", (t or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _cheapshark_id(g):
    if g.get("store") == "steam" and g.get("store_id"):
        found = _cs_get(f"{CHEAPSHARK}/games?steamAppID={g['store_id']}")
    else:
        found = _cs_get(f"{CHEAPSHARK}/games?title={urllib.parse.quote(g['title'])}&limit=10")
        found = [x for x in found if _norm(x.get("external")) == _norm(g["title"])]
    return found[0]["gameID"] if found else ""


def all_time_lows(games):
    """Look up each game's best-ever discount. Returns {key: {"cs_id", "low", "low_checked"}}."""
    now = datetime.now(timezone.utc)
    due = []
    for g in games:
        if g.get("pending") or g.get("bought") or not g.get("title"):
            continue
        checked = g.get("low_checked")
        if checked and (now - datetime.fromisoformat(checked)).days < LOWS_REFRESH_DAYS:
            continue
        due.append(g)
    due = due[:LOWS_PER_RUN]
    out, ids = {}, {}
    global last_error
    last_error = None
    for g in due:
        cs = g.get("cs_id")
        if cs is None:
            try:
                cs = _cheapshark_id(g)
            except urllib.error.HTTPError as e:
                last_error = f"HTTP {e.code} (retry after {e.headers.get('Retry-After') or '?'}s)"
                if e.code == 429:
                    break  # CheapShark says slow down: stop for this run, carry on next time
                continue
            except Exception as e:
                last_error = f"{type(e).__name__}: {e}"
                continue
        out[g["key"]] = {"cs_id": cs, "low_checked": now.isoformat(timespec="seconds")}
        if cs:
            ids[cs] = g["key"]
    cs_ids = list(ids)
    for i in range(0, len(cs_ids), 25):
        try:
            info = _cs_get(f"{CHEAPSHARK}/games?ids={','.join(cs_ids[i:i + 25])}")
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            for cs in cs_ids[i:i + 25]:
                out.pop(ids[cs], None)
            continue
        for cs, d in (info or {}).items():
            ever = (d or {}).get("cheapestPriceEver") or {}
            deals = (d or {}).get("deals") or []
            retail = next((float(x["retailPrice"]) for x in deals if x.get("storeID") == "1"), None) \
                or max((float(x["retailPrice"]) for x in deals), default=None)
            if ever.get("price") is None or not retail:
                continue
            pct = round((1 - float(ever["price"]) / retail) * 100)
            when = datetime.fromtimestamp(int(ever.get("date") or 0), timezone.utc).strftime("%Y-%m-%d") if ever.get("date") else None
            out[ids[cs]]["low"] = {"pct": max(pct, 0), "date": when}
    return out


# ------------------------------------------------------------------ IsThereAnyDeal (official API, free key)
# Adds UK prices from Fanatical, Humble Store and Green Man Gaming, plus each game's lowest UK price ever.
# The key comes from the ITAD_API_KEY GitHub secret and is only ever sent to api.isthereanydeal.com.
ITAD = "https://api.isthereanydeal.com"
ITAD_SHOPS = {"fanatical": ("fanatical",), "humble": ("humble",), "gmg": ("green", "man")}
ITAD_LOOKUPS_PER_RUN = 60
itad_note = ""  # one-line summary for the check log (never includes the key)


def _itad(path, key, params=None, body=None):
    q = urllib.parse.urlencode({**(params or {}), "key": key})
    req = urllib.request.Request(f"{ITAD}{path}?{q}", headers={**UA, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _itad_shop_ids(key, country):
    shops = _itad("/service/shops/v1", key, {"country": country})
    out = {}
    for s in shops if isinstance(shops, list) else []:
        name = (s.get("title") or s.get("name") or "").lower()
        for ours, words in ITAD_SHOPS.items():
            if all(w in name for w in words) and ours not in out:
                out[ours] = s.get("id")
    return out


def itad_prices(games, key, country="GB"):
    """{game key: {"itad_id", "alts": {fanatical/humble/gmg: offer|None}, "low"?}} for games ITAD knows."""
    global itad_note
    itad_note = ""
    shops = _itad_shop_ids(key, country)
    if not shops:
        itad_note = "couldn't find the shops in ITAD's shop list"
        return {}
    out, looked, missing = {}, 0, 0
    # 1) find each game's ITAD id (remembered in prices.json, so only new games are looked up)
    for g in games:
        if g.get("pending") or g.get("bought") or g.get("itad_id") is not None:
            continue
        if looked >= ITAD_LOOKUPS_PER_RUN:
            break
        looked += 1
        try:
            if g.get("store") == "steam" and g.get("store_id"):
                r = _itad("/games/lookup/v1", key, {"appid": g["store_id"]})
            else:
                r = _itad("/games/lookup/v1", key, {"title": g["title"]})
        except urllib.error.HTTPError as e:
            try:
                why = re.sub(r"\s+", " ", e.read().decode("utf-8", "replace"))[:200]
            except Exception:
                why = ""
            itad_note = f"lookup HTTP {e.code}: {why}".replace(key, "***")
            if e.code in (401, 403, 429):
                break
            continue
        gid = ((r or {}).get("game") or {}).get("id") if (r or {}).get("found") else None
        if g.get("store") != "steam" and gid and _norm(((r.get("game") or {}).get("title"))) != _norm(g["title"]):
            gid = None  # title lookups must be an exact match
        out[g["key"]] = {"itad_id": gid or ""}
        missing += not gid
    # 2) current UK prices at the three shops (+ lowest price ever), for every known game
    ids = {}
    for g in games:
        gid = (out.get(g["key"]) or {}).get("itad_id", g.get("itad_id"))
        if gid and not g.get("bought"):
            ids[gid] = g["key"]
    by_shop = {v: k for k, v in shops.items()}
    priced = 0
    gid_list = list(ids)
    for i in range(0, len(gid_list), 100):
        batch = gid_list[i:i + 100]
        data = _itad("/games/prices/v3", key, {"country": country, "nondeals": "true", "vouchers": "false",
                                               "shops": ",".join(str(s) for s in shops.values())}, batch)
        for item in data if isinstance(data, list) else []:
            gkey = ids.get(item.get("id"))
            if not gkey:
                continue
            alts = {s: None for s in shops}
            regular = []
            for d in item.get("deals") or []:
                ours = by_shop.get((d.get("shop") or {}).get("id"))
                price, reg = (d.get("price") or {}).get("amount"), (d.get("regular") or {}).get("amount")
                if reg:
                    regular.append(float(reg))
                if not ours or price is None:
                    continue
                offer = {"store_id": item["id"], "title": None, "url": d.get("url"), "via": "itad",
                         "price": float(price), "base_price": float(reg or price), "discount": int(d.get("cut") or 0),
                         "currency": (d.get("price") or {}).get("currency", "GBP")}
                if alts.get(ours) is None or offer["price"] < alts[ours]["price"]:
                    alts[ours] = offer
            entry = out.setdefault(gkey, {})
            entry["alts"] = alts
            low = ((item.get("historyLow") or {}).get("all") or {}).get("amount")
            if low is not None and regular:
                entry["low_gb"] = {"price": float(low), "pct": max(0, round((1 - float(low) / max(regular)) * 100))}
            priced += 1
    itad_note = f"shops {sorted(shops)}; looked up {looked} ({missing} not found); priced {priced} games" + \
                (f"; {itad_note}" if itad_note.startswith(("lookup", "couldn")) else "")
    return out


# ------------------------------------------------------------------ free games
def giveaways():
    data = _get("https://www.gamerpower.com/api/filter?platform=steam.epic-games-store.gog&type=game")
    out = []
    for x in data if isinstance(data, list) else []:
        title = re.sub(r"\s*\((?:Steam|Epic Games|GOG)\)\s*|\s*(?:Key\s+)?Giveaway\s*$", " ", x.get("title", "")).strip()
        out.append({"id": x["id"], "title": title or x.get("title"), "worth": x.get("worth"),
                    "platforms": x.get("platforms"), "end_date": x.get("end_date"),
                    "url": x.get("open_giveaway_url") or x.get("gamerpower_url"), "image": x.get("image")})
    return out
