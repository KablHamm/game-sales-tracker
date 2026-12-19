"""Wishlist storage and price checking.

Data lives in three files so the PC app and the GitHub cloud check never overwrite each other:
    data/wishlist.json  your games, target prices and region   (edited by you; synced to GitHub)
    data/prices.json    current prices, history, alert state    (written by price checks)
    data/local.json     this PC only: notification settings, ntfy topic, GitHub repo  (never uploaded)
`load()` merges them into one view and `save()` splits it back.
"""
import contextlib
import json
import os
import re
import time
import urllib.error
from datetime import datetime

try:
    import msvcrt
except ImportError:  # Linux (GitHub Actions)
    msvcrt = None
    import fcntl

import extras
import notify
from stores import STORES

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
WISHLIST_FILE = os.path.join(DATA_DIR, "wishlist.json")
PRICES_FILE = os.path.join(DATA_DIR, "prices.json")
LOCAL_FILE = os.path.join(DATA_DIR, "local.json")
LOCK_FILE = os.path.join(DATA_DIR, ".lock")
LOG_FILE = os.path.join(DATA_DIR, "check.log")

SUBSCRIBERS_FILE = os.path.join(DATA_DIR, "subscribers.json")  # phones that turned on web app notifications

IMPORT_FILE = os.path.join(DATA_DIR, "import.json")  # result of the last wishlist import run on GitHub

# Shared settings go to GitHub (the repo is public, so nothing personal here).
# cloud_imports lists which stores the cloud can import ("steam", "gog"); the profiles themselves are secrets.
SHARED_SETTINGS = {"country": "GB", "check_hours": 4, "cloud_imports": [],
                   "digest": "daily",     # summary notification: "daily", "weekly" or "off"
                   "free_games": True}    # notify about free games on Steam / Epic / GOG
GIVEAWAYS_FILE = os.path.join(DATA_DIR, "giveaways.json")  # current free-game giveaways (from GamerPower)
LOCAL_SETTINGS = {"desktop_enabled": True, "phone_enabled": False, "ntfy_topic": "",
                  "ntfy_server": "https://ntfy.sh", "github_repo": "", "steam_profile": "", "gog_profile": ""}
# "pending" holds a store link added from the phone web app; the next price check fills in the details
# target: price target; target_pct: alternative "alert at N% off"; bought: date you marked it bought
# (or it left an imported wishlist); source: which wishlist import it came from
# kind: "dlc" for add-ons; dlc_of / parent_title: the game a DLC belongs to
GAME_FIELDS = ("key", "store", "store_id", "title", "image", "url", "target", "target_pct", "added", "pending",
               "bought", "bought_reason", "source", "kind", "dlc_of", "parent_title")
HISTORY_LIMIT = 120
IN_CLOUD = bool(os.environ.get("GITHUB_ACTIONS"))

# Called (with no arguments) whenever wishlist.json changes, so the app can upload it to GitHub.
on_wishlist_saved = None


def log(msg):
    if IN_CLOUD:
        print(msg, flush=True)  # shows in the GitHub Actions run log (the log file isn't kept there)
    os.makedirs(DATA_DIR, exist_ok=True)
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n"
    try:
        # keep the log small
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 200_000:
            with open(LOG_FILE, encoding="utf-8") as f:
                tail = f.readlines()[-500:]
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


@contextlib.contextmanager
def locked():
    """Cross-process lock so the UI and the scheduled check never clobber each other's writes."""
    os.makedirs(DATA_DIR, exist_ok=True)
    fh = open(LOCK_FILE, "a+")
    if msvcrt is None:
        fcntl.flock(fh, fcntl.LOCK_EX)
    else:
        for _ in range(300):
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.1)
        else:
            fh.close()
            raise TimeoutError("Wishlist file is busy")
    try:
        yield
    finally:
        if msvcrt is None:
            fcntl.flock(fh, fcntl.LOCK_UN)
        else:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        fh.close()


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _dump(obj):
    return json.dumps(obj, indent=1, ensure_ascii=False) + "\n"


def _write(path, obj):
    """Atomic write. Returns True if the file's content changed."""
    text = _dump(obj)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)
    return True


def local_settings():
    if IN_CLOUD:  # GitHub Actions: phone alerts only, topic from the repository secret
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        return {**LOCAL_SETTINGS, "desktop_enabled": False, "phone_enabled": bool(topic),
                "ntfy_topic": topic, "ntfy_server": os.environ.get("NTFY_SERVER") or LOCAL_SETTINGS["ntfy_server"]}
    out = dict(LOCAL_SETTINGS)
    out.update({k: v for k, v in _read(LOCAL_FILE).items() if k in LOCAL_SETTINGS})
    return out


def load():
    wl, pr = _read(WISHLIST_FILE), _read(PRICES_FILE)
    settings = dict(SHARED_SETTINGS)
    settings.update({k: v for k, v in wl.get("settings", {}).items() if k in SHARED_SETTINGS})
    local = local_settings()
    if not IN_CLOUD and not os.path.exists(LOCAL_FILE):
        # migrate from the older single-file format
        local.update({k: v for k, v in wl.get("settings", {}).items() if k in LOCAL_SETTINGS})
    settings.update(local)
    prices = pr.get("prices", {})
    games = []
    for g in wl.get("games", []):
        games.append({**{k: v for k, v in prices.get(g["key"], {}).items()}, **g})
    # meta: check bookkeeping (last summary sent, giveaways already announced)
    return {"settings": settings, "games": games, "last_check": pr.get("last_check"), "meta": pr.get("meta", {})}


def save(data):
    s = data["settings"]
    wishlist = {"settings": {k: s.get(k, v) for k, v in SHARED_SETTINGS.items()},
                "games": [{k: g.get(k) for k in GAME_FIELDS} for g in data["games"]]}
    prices = {"last_check": data.get("last_check"), "meta": data.get("meta") or {},
              "prices": {g["key"]: {k: v for k, v in g.items() if k not in GAME_FIELDS} for g in data["games"]}}
    changed = _write(WISHLIST_FILE, wishlist)
    _write(PRICES_FILE, prices)
    if not IN_CLOUD:
        _write(LOCAL_FILE, {k: s.get(k, v) for k, v in LOCAL_SETTINGS.items()})
    if changed and on_wishlist_saved:
        on_wishlist_saved()


@contextlib.contextmanager
def editing():
    """with editing() as data: ...  -> loads, lets you change, saves."""
    with locked():
        data = load()
        yield data
        save(data)


def game_key(store, store_id):
    return f"{store}:{store_id}"


def now_iso():
    # includes the UTC offset, so times from the GitHub (UTC) check display correctly on your PC
    return datetime.now().astimezone().isoformat(timespec="seconds")


def apply_price(game, p):
    """Record a fresh price on a game entry, keeping history and lowest-seen."""
    game["checked"] = now_iso()
    if p is None:
        game["error"] = "Not found in this store/region"
        return
    game.pop("error", None)
    game.update({k: p[k] for k in ("price", "base_price", "discount", "currency")})
    if p.get("kind") == "dlc":  # the store says it's DLC (e.g. added by link, search or wishlist import)
        game["store_kind"] = "dlc"
        if p.get("parent_key"):
            game["store_parent"] = p["parent_key"]
    price = p["price"]
    if price is None:
        return
    if game.get("lowest") is None or price < game["lowest"]:
        game["lowest"] = price
    hist = game.setdefault("history", [])
    if not hist or hist[-1][1] != price:
        hist.append([datetime.now().strftime("%Y-%m-%d"), price])
        del hist[:-HISTORY_LIMIT]


def add_games(entries, target=None):
    """Add search results / imported items. Returns number newly added."""
    added = 0
    with editing() as data:
        existing = {g["key"]: g for g in data["games"]}
        for e in entries:
            key = game_key(e["store"], e["store_id"])
            if key in existing:
                if target is not None:
                    existing[key]["target"] = target
                continue
            g = {"key": key, "store": e["store"], "store_id": str(e["store_id"]), "title": e["title"],
                 "image": e.get("image"), "url": e.get("url"), "target": target, "added": now_iso(),
                 "notified_price": None}
            if e.get("kind") == "dlc":
                parent = e.get("dlc_of") or e.get("parent_key")
                g.update({"kind": "dlc", "dlc_of": parent,
                          "parent_title": e.get("parent_title") or (existing.get(parent) or {}).get("title")})
            apply_price(g, e)
            data["games"].append(g)
            existing[key] = g
            added += 1
    return added


def best_price(g):
    """Lowest current price across the game's own store and its matches on other stores."""
    best = g.get("best")
    return best["price"] if best else g.get("price")


def sync_wishlist_source(store, source, on_list_keys):
    """After a wishlist import: tag games that are on that wishlist, and move ones that have left it
    (usually because you bought them) to Bought. Games you added yourself are never moved."""
    left, back = [], []
    with editing() as data:
        for g in data["games"]:
            if g["store"] != store or g.get("pending"):
                continue
            if g["key"] in on_list_keys:
                g["source"] = source
                if g.get("bought") and g.get("bought_reason"):  # moved automatically, but it's back
                    g["bought"] = g["bought_reason"] = None
                    back.append(g["title"])
            elif g.get("source") == source and not g.get("bought"):
                g["bought"] = now_iso()
                g["bought_reason"] = f"Left your {STORES[store].name} wishlist"
                left.append(g["title"])
    if left:
        log(f"Moved to Bought (left the {store} wishlist): {', '.join(left)}")
    return left, back


def effective_target(g):
    """The price that triggers an alert: a fixed price target, or N% off the game's normal price."""
    if g.get("target") is not None:
        return g["target"]
    pct = g.get("target_pct")
    if pct:
        base = g.get("base_price") or (g.get("best") or {}).get("base_price")
        if base:
            return round(base * (1 - pct / 100), 2)
    return None


def is_hit(g):
    p, t = best_price(g), effective_target(g)
    return not g.get("bought") and t is not None and p is not None and p <= t


def target_text(g):
    cur = g.get("currency", "GBP")
    t = effective_target(g)
    if g.get("target") is None and g.get("target_pct"):
        return f"{g['target_pct']:g}% off" + (f" ({fmt_money(t, cur)})" if t is not None else "")
    return fmt_money(t, cur) if t is not None else "none"


# ------------------------------------------------------------------ other-store matching
MATCH_PER_RUN = 40          # games looked up on other stores per check (keeps each run short and polite)
REMATCH_DAYS = 30           # look again for games that weren't found everywhere
MATCH_VERSION = 2           # bump to redo matches after changing the rules (2: Xbox = console version)

# Platform noise in store titles, e.g. "Rust Console Edition X|S", "Cuphead (PC)", "... for Xbox One"
_TITLE_NOISE = (" standard edition", " console edition x s", " console edition", " xbox series x s", " xbox one series x s",
                " for xbox one", " for xbox series x s", " xbox one edition", " xbox edition", " xbox one",
                " for windows 10", " for windows", " windows 10", " windows edition", " pc")


def norm_title(t):
    """Strict comparison key: same words, ignoring ™/®, punctuation and platform/'Standard Edition' noise."""
    t = (t or "").lower().replace("&", " and ")
    t = re.sub(r"[™®©]", "", t)
    t = re.sub(r"\((?:pc|windows[^)]*|xbox[^)]*|[^)]*standard edition)\)", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    changed = True
    while changed:
        changed = False
        for suffix in _TITLE_NOISE:
            if t.endswith(suffix):
                t, changed = t[: -len(suffix)].strip(), True
    return t


def _counts(g, store, alt):
    """Whether another store's offer should count as 'cheaper'. Xbox means the console version, so an
    Xbox listing that's PC-only doesn't count; a £0 listing for a paid game is never a real offer."""
    if not alt or alt.get("price") is None:
        return False
    if store == "xbox" and alt.get("console") is False:
        return False
    if alt["price"] == 0 and (g.get("price") or alt.get("base_price") or 0) > 0:
        return False
    return True


def best_offer(g):
    offers = []
    if g.get("price") is not None:
        offers.append((g["price"], g["store"], g.get("url"), g.get("discount") or 0, g.get("base_price")))
    for store, alt in (g.get("alts") or {}).items():
        if _counts(g, store, alt):
            offers.append((alt["price"], store, alt.get("url"), alt.get("discount") or 0, alt.get("base_price")))
    if not offers:
        return None
    price, store, url, disc, base = min(offers, key=lambda o: (o[0], o[1] != g["store"]))  # ties: own store
    own = g.get("price")
    if store != g["store"] and own is not None and own - price < max(0.5, own * 0.03):
        # only a real saving counts (at least 50p or 3%), not a 1p rounding difference
        return {"store": g["store"], "price": own, "url": g.get("url"), "discount": g.get("discount") or 0,
                "base_price": g.get("base_price")}
    return {"store": store, "price": price, "url": url, "discount": disc, "base_price": base}


def find_alternatives(games, country, limit=None):
    """Look up games on the other stores by exact (normalised) title. Returns {key: {"alts", "alts_checked"}}."""
    limit = limit or MATCH_PER_RUN
    today = datetime.now().astimezone()
    due = []
    for g in games:
        if g.get("pending") or g.get("bought") or not g.get("store_id") or not g.get("title"):
            continue
        checked = g.get("alts_checked")
        if checked and g.get("alts_version") == MATCH_VERSION:
            age = (today - datetime.fromisoformat(checked)).days
            if age < REMATCH_DAYS or all((g.get("alts") or {}).get(s) for s in STORES if s != g["store"]):
                continue
        due.append(g)
    found, failed = {}, set()
    for g in due[:limit]:
        want = norm_title(g["title"])
        term = re.sub(r"[™®©]", "", g["title"]).strip()
        alts, ok = dict(g.get("alts") or {}), True
        if g.get("alts_version") != MATCH_VERSION:
            alts.pop("xbox", None)  # matched under older rules: look for the console version again
        for store in STORES:
            if store == g["store"] or store in failed or alts.get(store):
                continue
            try:
                results = STORES[store].search(term, country, 48) if store == "gog" else STORES[store].search(term, country)
            except Exception as e:  # store busy or blocking: try this game again next run
                log(f"Matching paused for {store}: {e!r}")
                failed.add(store)
                ok = False
                continue
            same = [r for r in results if norm_title(r["title"]) == want]
            # prefer: Xbox console versions, then real (non-£0) prices, then the store's own ranking
            same.sort(key=lambda r: (store == "xbox" and not r.get("console"), not r.get("price")))
            m = same[0] if same else None
            alts[store] = None if not m else {k: m.get(k) for k in ("store_id", "title", "url", "pc", "console")
                                               if m.get(k) is not None}
            if m:
                alts[store].update({k: m.get(k) for k in ("price", "base_price", "discount", "currency")})
        if ok:
            found[g["key"]] = {"alts": alts, "alts_checked": now_iso(), "alts_version": MATCH_VERSION}
        elif any(alts.values()):
            found[g["key"]] = {"alts": alts}
    if found:
        log(f"Looked up {len(found)} game(s) on other stores")
    return found


def fetch_all(games, country, extra=None):
    """Fetch prices for all games (and extra {store: ids}), grouped by store. Returns {key: price|None} plus errors."""
    results, errors = {}, []
    by_store = {s: list(ids) for s, ids in (extra or {}).items()}
    for g in games:
        if g.get("pending") or g.get("bought") or not g.get("store_id"):
            continue
        by_store.setdefault(g["store"], []).append(g["store_id"])
    for store, ids in by_store.items():
        ids = list(dict.fromkeys(ids))
        try:
            prices = STORES[store].prices(ids, country)
            for i in ids:
                results[game_key(store, i)] = prices.get(i)
        except Exception as e:  # one store being down shouldn't stop the others
            errors.append(f"{STORES[store].name}: {e}")
            log(f"ERROR fetching {store}: {e!r}")
    return results, errors


def resolve_pending():
    """Games added from the phone web app arrive as just a store link. Look them up and fill in the details."""
    with editing() as data:
        country = data["settings"]["country"]
        if not any(g.get("pending") for g in data["games"]):
            return
        by_key = {}
        for g in data["games"]:
            link = g.get("pending")
            if not link:
                by_key.setdefault(g["key"], g)
                continue
            by_name = link.startswith("search:")  # picked by name in the phone app's search (GOG)
            try:
                if by_name:
                    want = norm_title(link[7:])
                    found = [r for r in STORES[g["store"]].search(link[7:], country, *([48] if g["store"] == "gog" else []))
                             if norm_title(r["title"]) == want]
                else:
                    found = STORES[g["store"]].search(link, country)
            except Exception as e:
                g["error"] = f"Couldn't look this up yet ({e}). Will retry."
                by_key[g["key"]] = g
                continue
            if not found:
                g["error"] = (f"Couldn't find \"{link[7:]}\" on {STORES[g['store']].name}. Try pasting its store link."
                              if by_name else "Couldn't find a game at that link. Check it and add it again.")
                g["checked"] = now_iso()
                by_key[g["key"]] = g
                continue
            r = found[0]
            key = game_key(r["store"], r["store_id"])
            if key in by_key:  # already tracked: just take the new target
                if g.get("target") is not None:
                    by_key[key]["target"] = g["target"]
                    by_key[key]["notified_price"] = None
                continue
            new = {"key": key, "store": r["store"], "store_id": str(r["store_id"]), "title": r["title"],
                   "image": r.get("image"), "url": r.get("url"), "target": g.get("target"),
                   "added": g.get("added") or now_iso(), "notified_price": None}
            apply_price(new, r)
            by_key[key] = new
            log(f"Added from phone: {r['title']}")
        data["games"] = list(by_key.values())


def check(send_notifications=True, match=True):
    """Fetch current prices (including the same game on other stores), save them, and notify
    about games whose best price is at/below target.

    A game only notifies once per price: again only if it drops further, or after it
    has gone back above your target and returned.
    """
    resolve_pending()
    snapshot = load()
    country = snapshot["settings"]["country"]
    matched = find_alternatives(snapshot["games"], country) if match else {}
    extra = {}
    for g in snapshot["games"]:
        alts = matched[g["key"]]["alts"] if g["key"] in matched else (g.get("alts") or {})
        for store, alt in alts.items():
            if alt and alt.get("store_id") and store in STORES and alt.get("via") != "itad":
                extra.setdefault(store, []).append(alt["store_id"])
    results, errors = fetch_all(snapshot["games"], country, extra)
    ext = gather_extras(snapshot, country) if match else {}

    hits, released, checked = [], [], 0
    with editing() as data:
        for g in data["games"]:
            if g["key"] in matched:
                g.update(matched[g["key"]])
            if g["key"] in results:
                p = results[g["key"]]
                apply_price(g, p)
                checked += 1
                if p and p.get("price") is None:
                    g["unreleased"] = True          # on the store but not on sale yet
                elif p and g.pop("unreleased", None) and send_notifications and not g.get("bought"):
                    released.append(dict(g))        # just came out / opened for pre-order
            for store, alt in (g.get("alts") or {}).items():
                p = results.get(game_key(store, alt["store_id"])) if alt and store in STORES else None
                if p:
                    alt.update({k: p[k] for k in ("price", "base_price", "discount", "currency")})
            it = ext.get("itad", {}).get(g["key"], {})
            if "itad_id" in it:
                g["itad_id"] = it["itad_id"]
            if it.get("alts"):  # Fanatical / Humble / Green Man Gaming (UK prices via IsThereAnyDeal)
                g.setdefault("alts", {}).update(it["alts"])
            g["best"] = best_offer(g)
            if ext.get("gamepass") is not None:
                g["gamepass"] = extras.gamepass_for(g, ext["gamepass"])
            g.update(ext.get("lows", {}).get(g["key"], {}))
            g.update(ext.get("dlc", {}).get(g["key"], {}))
            if it.get("low_gb"):  # IsThereAnyDeal's UK all-time low is better than the US-based estimate
                g["low"] = {**it["low_gb"], "date": None, "uk": True}
            if is_hit(g):
                last = g.get("notified_price")
                if send_notifications and (last is None or best_price(g) < last):
                    hits.append(dict(g))
                    g["notified_price"] = best_price(g)
            elif best_price(g) is not None:
                g["notified_price"] = None  # back above target: re-arm the alert
        data["last_check"] = now_iso()
        meta = data.setdefault("meta", {})
        new_free = []
        if ext.get("giveaways") is not None:
            seen = set(meta.get("giveaways_seen") or [])
            new_free = [x for x in ext["giveaways"] if x["id"] not in seen] if "giveaways_seen" in meta else []
            meta["giveaways_seen"] = sorted(seen | {x["id"] for x in ext["giveaways"]})[-300:]
            _write(GIVEAWAYS_FILE, {"updated": now_iso(), "giveaways": ext["giveaways"]})
        digest = digest_text(data) if send_notifications and digest_due(data) else None
        if digest:
            meta["last_digest"] = now_iso()
        settings = dict(data["settings"])
    results = {k: v for k, v in results.items() if k in {g["key"] for g in snapshot["games"]}}

    log(f"Checked {len(results)} game(s); {len(hits)} new deal(s)" + (f"; errors: {errors}" if errors else ""))
    if send_notifications:
        if hits:
            errors += notify_hits(hits, settings)
        for g in released[:3]:
            cur = g.get("currency", "GBP")
            errors += send(f"📅 {g['title']} is out!",
                           f"Now available on {STORES[g['store']].name} for {fmt_money(g['price'], cur)}"
                           + (f" ({g['discount']}% off)" if g.get("discount") else "") + ".", g.get("url"), settings)
        if settings.get("free_games", True):
            for x in new_free[:3]:
                errors += send(f"🎁 Free game: {x['title']}",
                               f"Free on {x.get('platforms') or 'PC'}" + (f" (normally {x['worth']})" if x.get("worth") not in (None, "N/A") else "")
                               + (f" until {x['end_date'][:10]}" if x.get("end_date") not in (None, "N/A") else "") + ".",
                               x.get("url"), settings)
        if digest:
            errors += send(*digest, settings)
    return {"checked": len(results), "hits": hits, "errors": errors}


DLC_PER_RUN = 30
DLC_REFRESH_DAYS = 7


def is_dlc(g):
    return g.get("kind") == "dlc" or g.get("store_kind") == "dlc"


def find_dlc(games, country):
    """Each game's DLC with prices, so the apps can offer them. Returns {key: {"dlc_list", "dlc_checked"}}."""
    now = datetime.now().astimezone()
    due = [g for g in games if not (g.get("pending") or g.get("bought") or is_dlc(g) or not g.get("store_id"))
           and (not g.get("dlc_checked") or (now - datetime.fromisoformat(g["dlc_checked"])).days >= DLC_REFRESH_DAYS)]
    out = {}
    for g in due[:DLC_PER_RUN]:
        try:
            if g["store"] == "steam":
                found = STORES["steam"].dlc_for(g["store_id"], country)
                time.sleep(1)  # Steam's store API asks for a gentle pace
            else:
                found = STORES[g["store"]].dlc_for(g["title"], country)
        except Exception as e:
            log(f"DLC lookup paused ({g['store']}): {type(e).__name__}: {e}")
            if g["store"] == "steam":
                break
            continue
        keep = ("store", "store_id", "title", "image", "url", "price", "base_price", "discount", "currency", "console", "pc")
        out[g["key"]] = {"dlc_list": [{k: d.get(k) for k in keep if d.get(k) is not None} for d in found[:25]],
                         "dlc_checked": now.isoformat(timespec="seconds")}
    if out:
        log(f"DLC: checked {len(out)} game(s), {sum(len(v['dlc_list']) for v in out.values())} DLC found")
    return out


def gather_extras(snapshot, country):
    """Game Pass lists, all-time lows and free-game giveaways. Each part is optional: if a source is
    down, that part is skipped and the previous values are kept."""
    out = {}
    try:
        out["gamepass"] = extras.gamepass_catalog(country)
    except Exception as e:
        log(f"Game Pass lists unavailable: {e!r}")
    try:
        out["lows"] = extras.all_time_lows(snapshot["games"])
        log(f"All-time lows: looked up {len(out['lows'])}, found {sum(1 for v in out['lows'].values() if v.get('low'))}"
            + (f" (last problem: {extras.last_error})" if extras.last_error else ""))
    except Exception as e:
        log(f"All-time lows unavailable: {e!r}")
    try:
        out["dlc"] = find_dlc(snapshot["games"], country)
    except Exception as e:
        log(f"DLC lookups unavailable: {e!r}")
    itad_key = os.environ.get("ITAD_API_KEY", "").strip()
    if itad_key:
        try:
            out["itad"] = extras.itad_prices(snapshot["games"], itad_key, country)
            log(f"IsThereAnyDeal: {extras.itad_note}")
        except urllib.error.HTTPError as e:
            log(f"IsThereAnyDeal unavailable: HTTP {e.code} {e.reason} ({extras.itad_note or 'no details'})")
        except Exception as e:
            log(f"IsThereAnyDeal unavailable: {type(e).__name__}: {e}")
    try:
        out["giveaways"] = extras.giveaways()
    except Exception as e:
        log(f"Giveaways unavailable: {e!r}")
    return out


def _uk_now():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/London"))
    except Exception:
        return datetime.now()


def digest_due(data):
    """Daily: first check after 8am each day. Weekly: first check after 8am on Monday."""
    mode = data["settings"].get("digest", "daily")
    if mode not in ("daily", "weekly"):
        return False
    now = _uk_now()
    if now.hour < 8 or (mode == "weekly" and now.weekday() != 0):
        return False
    last = (data.get("meta") or {}).get("last_digest")
    if last:
        last_day = datetime.fromisoformat(last).astimezone(now.tzinfo).date() if now.tzinfo else datetime.fromisoformat(last).date()
        if last_day == now.date():
            return False
    return True


def digest_text(data):
    """'12 games on sale' summary, or None if nothing is on sale."""
    live = [g for g in data["games"] if not g.get("bought") and not g.get("pending")]
    on_sale = [g for g in live if (g.get("best") or {}).get("discount") or g.get("discount")]
    if not on_sale:
        return None
    at_target = [g for g in live if is_hit(g)]
    top = max(on_sale, key=lambda g: (g.get("best") or {}).get("discount") or g.get("discount") or 0)
    best = top.get("best") or {"discount": top.get("discount"), "price": top.get("price"), "store": top["store"]}
    cur = top.get("currency", "GBP")
    parts = []
    if at_target:
        names = ", ".join(g["title"] for g in at_target[:3]) + ("…" if len(at_target) > 3 else "")
        parts.append(f"{len(at_target)} at your price: {names}.")
    parts.append(f"Biggest: {top['title']} {best.get('discount') or 0}% off ({fmt_money(best['price'], cur)} on {store_name(best['store'])}).")
    gp = [g for g in on_sale if g.get("gamepass")]
    if gp:
        parts.append(f"{len(gp)} of them are on Game Pass.")
    title = f"🎮 {len(on_sale)} of your games are on sale"
    return title, " ".join(parts), None


EXTRA_STORE_NAMES = {"fanatical": "Fanatical", "humble": "Humble Store", "gmg": "Green Man Gaming"}


def store_name(s):
    return STORES[s].name if s in STORES else EXTRA_STORE_NAMES.get(s, s)


def fmt_money(amount, currency):
    sym = {"GBP": "£", "USD": "$", "EUR": "€", "CAD": "CA$", "AUD": "A$"}.get(currency, currency + " ")
    return f"{sym}{amount:,.2f}"


def deal_text(g):
    """Title, body and link for an alert, using whichever store is cheapest."""
    cur = g.get("currency", "GBP")
    best = g.get("best") or {"store": g["store"], "price": g["price"], "url": g.get("url"),
                             "discount": g.get("discount"), "base_price": g.get("base_price")}
    store = store_name(best["store"])
    body = f"Now {fmt_money(best['price'], cur)} on {store}"
    if best.get("discount"):
        body += f" ({best['discount']}% off {fmt_money(best['base_price'], cur)})"
    elsewhere = best["store"] != g["store"]
    if elsewhere and g.get("price") is not None:
        body += f". On {STORES[g['store']].name} it's {fmt_money(g['price'], cur)}"
    body += f". Your target: {target_text(g)}"
    if g.get("gamepass"):
        body += ". It's also on Game Pass"
    title = f"🎮 {g['title']} hit your price" + (f" on {store}!" if elsewhere else "!")
    return title, body, best.get("url") or g.get("url")


def send(title, body, url, settings):
    """Send one alert to every enabled channel. Returns a list of error strings (empty if all OK)."""
    errors = []
    if settings.get("desktop_enabled", True) and os.name == "nt":
        try:
            notify.toast(title, body, url)
        except Exception as e:
            errors.append(f"Windows notification: {e}")
    if settings.get("phone_enabled") and settings.get("ntfy_topic"):
        try:
            notify.phone(settings["ntfy_topic"], title, body, url, settings.get("ntfy_server"))
        except Exception as e:
            errors.append(f"Phone notification: {e}")
    send_web_push.last_sent = 0
    errors += send_web_push(title, body, url)
    if IN_CLOUD:
        save_to_inbox(title, body, url, delivered=send_web_push.last_sent > 0)
    for e in errors:
        log(f"ERROR {e}")
    return errors


INBOX_FILE = os.path.join(DATA_DIR, "alerts.json")  # recent alerts, so the phone app can show any you missed
INBOX_LIMIT = 60


def save_to_inbox(title, body, url, delivered):
    with locked():
        inbox = _read(INBOX_FILE)
        alerts = inbox.get("alerts", [])
        alerts.insert(0, {"id": f"{int(time.time() * 1000)}-{len(alerts)}", "at": now_iso(), "title": title,
                          "body": body, "url": url, "delivered": bool(delivered)})
        inbox["alerts"] = alerts[:INBOX_LIMIT]
        _write(INBOX_FILE, inbox)


def send_web_push(title, body, url):
    """Push to every phone that turned on notifications in the web app (cloud check only:
    the signing key is a GitHub secret). Phones that unsubscribed are removed from the list."""
    key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    if not key:
        return []
    subs = _read(SUBSCRIBERS_FILE).get("subscriptions", [])
    if not subs:
        log("Web push: no phones have notifications on (saved to the inbox)")
        return []
    sent, expired, errors = notify.web_push(subs, title, body, url, key, os.environ.get("WEB_APP_URL", ""))
    send_web_push.last_sent = sent
    if expired:
        with locked():
            current = _read(SUBSCRIBERS_FILE)
            current["subscriptions"] = [s for s in current.get("subscriptions", []) if s["endpoint"] not in expired]
            _write(SUBSCRIBERS_FILE, current)
        reasons = "; ".join(getattr(notify.web_push, "last_expired_reasons", []) or []) or "no details"
        log(f"Removed {len(expired)} phone(s) the push service no longer accepts ({reasons})")
    log(f"Web push: sent to {sent} phone(s)")
    return errors


def notify_hits(hits, settings):
    errors = []
    for g in hits[:4]:
        title, body, url = deal_text(g)
        errors += send(title, body, url, settings)
    if len(hits) > 4:
        errors += send(f"🎮 {len(hits) - 4} more games hit your price",
                       ", ".join(g["title"] for g in hits[4:9]), None, settings)
    return errors
