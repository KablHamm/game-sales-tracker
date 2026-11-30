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
import time
from datetime import datetime

try:
    import msvcrt
except ImportError:  # Linux (GitHub Actions)
    msvcrt = None
    import fcntl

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
SHARED_SETTINGS = {"country": "GB", "check_hours": 4, "cloud_imports": []}
LOCAL_SETTINGS = {"desktop_enabled": True, "phone_enabled": False, "ntfy_topic": "",
                  "ntfy_server": "https://ntfy.sh", "github_repo": "", "steam_profile": "", "gog_profile": ""}
# "pending" holds a store link added from the phone web app; the next price check fills in the details
GAME_FIELDS = ("key", "store", "store_id", "title", "image", "url", "target", "added", "pending")
HISTORY_LIMIT = 120
IN_CLOUD = bool(os.environ.get("GITHUB_ACTIONS"))

# Called (with no arguments) whenever wishlist.json changes, so the app can upload it to GitHub.
on_wishlist_saved = None


def log(msg):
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
    return {"settings": settings, "games": games, "last_check": pr.get("last_check")}


def save(data):
    s = data["settings"]
    wishlist = {"settings": {k: s.get(k, v) for k, v in SHARED_SETTINGS.items()},
                "games": [{k: g.get(k) for k in GAME_FIELDS} for g in data["games"]]}
    prices = {"last_check": data.get("last_check"),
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
            apply_price(g, e)
            data["games"].append(g)
            existing[key] = g
            added += 1
    return added


def is_hit(g):
    return g.get("target") is not None and g.get("price") is not None and g["price"] <= g["target"]


def fetch_all(games, country):
    """Fetch prices for all games, grouped by store. Returns {key: price|None} plus store errors."""
    results, errors = {}, []
    by_store = {}
    for g in games:
        if g.get("pending") or not g.get("store_id"):
            continue
        by_store.setdefault(g["store"], []).append(g["store_id"])
    for store, ids in by_store.items():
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
            try:
                found = STORES[g["store"]].search(link, country)
            except Exception as e:
                g["error"] = f"Couldn't look this up yet ({e}). Will retry."
                by_key[g["key"]] = g
                continue
            if not found:
                g["error"] = "Couldn't find a game at that link. Check it and add it again."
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


def check(send_notifications=True):
    """Fetch current prices, save them, and notify about games at/below target.

    A game only notifies once per price: again only if it drops further, or after it
    has gone back above your target and returned.
    """
    resolve_pending()
    snapshot = load()
    country = snapshot["settings"]["country"]
    results, errors = fetch_all(snapshot["games"], country)

    hits = []
    with editing() as data:
        for g in data["games"]:
            if g["key"] not in results:
                continue
            apply_price(g, results[g["key"]])
            if is_hit(g):
                last = g.get("notified_price")
                if send_notifications and (last is None or g["price"] < last):
                    hits.append(dict(g))
                    g["notified_price"] = g["price"]
            elif g.get("price") is not None:
                g["notified_price"] = None  # back above target: re-arm the alert
        data["last_check"] = now_iso()

    log(f"Checked {len(results)} game(s); {len(hits)} new deal(s)" + (f"; errors: {errors}" if errors else ""))
    if send_notifications and hits:
        errors += notify_hits(hits, data["settings"])
    return {"checked": len(results), "hits": hits, "errors": errors}


def fmt_money(amount, currency):
    sym = {"GBP": "£", "USD": "$", "EUR": "€", "CAD": "CA$", "AUD": "A$"}.get(currency, currency + " ")
    return f"{sym}{amount:,.2f}"


def deal_text(g):
    cur = g.get("currency", "GBP")
    body = f"Now {fmt_money(g['price'], cur)} on {STORES[g['store']].name}"
    if g.get("discount"):
        body += f" ({g['discount']}% off {fmt_money(g['base_price'], cur)})"
    body += f". Your target: {fmt_money(g['target'], cur)}"
    return f"🎮 {g['title']} hit your price!", body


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
    errors += send_web_push(title, body, url)
    for e in errors:
        log(f"ERROR {e}")
    return errors


def send_web_push(title, body, url):
    """Push to every phone that turned on notifications in the web app (cloud check only:
    the signing key is a GitHub secret). Phones that unsubscribed are removed from the list."""
    key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    if not key:
        return []
    subs = _read(SUBSCRIBERS_FILE).get("subscriptions", [])
    if not subs:
        return []
    sent, expired, errors = notify.web_push(subs, title, body, url, key, os.environ.get("WEB_APP_URL", ""))
    if expired:
        with locked():
            current = _read(SUBSCRIBERS_FILE)
            current["subscriptions"] = [s for s in current.get("subscriptions", []) if s["endpoint"] not in expired]
            _write(SUBSCRIBERS_FILE, current)
        log(f"Removed {len(expired)} phone(s) that turned notifications off")
    log(f"Web push: sent to {sent} phone(s)")
    return errors


def notify_hits(hits, settings):
    errors = []
    for g in hits[:4]:
        title, body = deal_text(g)
        errors += send(title, body, g.get("url"), settings)
    if len(hits) > 4:
        errors += send(f"🎮 {len(hits) - 4} more games hit your price",
                       ", ".join(g["title"] for g in hits[4:9]), None, settings)
    return errors
