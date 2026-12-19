"""Wishlist: game price alerts.

    python app.py              open the wishlist manager in your browser
    python app.py --check      check prices now and notify (what the scheduled task runs)
    python app.py --test-toast show a sample notification
    python app.py --cloud-setup [repo-name]   put it on GitHub so checks run while your PC is off
    python app.py --publish    upload code changes to your GitHub repo
"""
import json
import os
import re
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import github_sync
import notify
import scheduler
import tracker
from stores import GOG, REGIONS, STORES, Steam, is_dlc_of

HOST, PORT = "127.0.0.1", 8765
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html")
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def cloud_repo():
    return tracker.local_settings().get("github_repo") or ""


def _wishlist_changed():
    repo = cloud_repo()
    if repo:
        github_sync.push_async(repo)


tracker.on_wishlist_saved = _wishlist_changed


def state(pull=True):
    repo = cloud_repo()
    cloud = None
    if repo:
        try:
            github_sync.retry_pending(repo)
            if pull:
                github_sync.pull(repo)
            cloud = github_sync.status(repo)
        except Exception as e:
            cloud = {"repo": repo, "url": f"https://github.com/{repo}", "error": str(e)}
    data = tracker.load()
    data["giveaways"] = tracker._read(tracker.GIVEAWAYS_FILE).get("giveaways", [])
    return {**data, "regions": {k: v["name"] for k, v in REGIONS.items()},
            "stores": {k: s.name for k, s in STORES.items()}, "schedule": scheduler.status(), "cloud": cloud}


def cloud_setup(name):
    name = (name or "game-sales-tracker").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name):
        raise ValueError("Repository name can only use letters, numbers, '.', '-' and '_'")
    with tracker.editing() as d:
        s = d["settings"]
        hours = s["check_hours"]
        topic = s["ntfy_topic"] if s["phone_enabled"] else None  # optional: ntfy alerts too
    repo = github_sync.setup(name, hours, topic)
    with tracker.editing() as d:
        d["settings"]["github_repo"] = repo
    github_sync.enable_web_app(repo, hours)  # phone web app with its own notifications
    scheduler.uninstall()  # GitHub does the checks now; avoids double alerts
    try:
        github_sync.trigger_check(repo)  # first check straight away
    except Exception as e:
        tracker.log(f"Couldn't start first cloud check: {e}")
    return repo


def import_steam(profile):
    steamid = Steam.resolve_steamid(profile)
    appids = Steam.wishlist_appids(steamid)
    data = tracker.load()
    have = {g["key"] for g in data["games"]}
    new_ids = [a for a in appids if tracker.game_key("steam", a) not in have]
    details = Steam.details(new_ids, data["settings"]["country"]) if new_ids else {}
    added = tracker.add_games([details[a] for a in new_ids if a in details])
    left, _ = tracker.sync_wishlist_source("steam", "steam-wishlist", {tracker.game_key("steam", a) for a in appids})
    with tracker.editing() as d:
        d["settings"]["steam_profile"] = profile.strip()
    return {"wishlist_size": len(appids), "added": added, "already": len(appids) - len(new_ids), "bought": len(left)}


def import_gog(profile):
    country = tracker.load()["settings"]["country"]
    found, total = GOG.wishlist(profile, country)
    have = {g["key"] for g in tracker.load()["games"]}
    new = [g for g in found if tracker.game_key("gog", g["store_id"]) not in have]
    added = tracker.add_games(new)
    left = []
    if len(found) >= total:  # only when the whole list was read, so nothing is moved by mistake
        left, _ = tracker.sync_wishlist_source("gog", "gog-wishlist", {tracker.game_key("gog", g["store_id"]) for g in found})
    with tracker.editing() as d:
        d["settings"]["gog_profile"] = profile.strip()
    return {"wishlist_size": total, "added": added, "already": len(found) - len(new), "bought": len(left)}


def search_with_dlc(store, term, country):
    """Store search, plus the full DLC list of the best-matching game (a name search only finds some of it)."""
    res = STORES[store].search(term, country)
    game = next((r for r in res if r.get("kind") != "dlc"), None)
    if game and not re.search(r"https?://", term):
        try:
            extra = STORES[store].dlc_for(game["store_id"] if store == "steam" else game["title"], country)
        except Exception as e:
            tracker.log(f"DLC lookup for search failed: {e!r}")
            extra = []
        seen = {(r["store"], str(r["store_id"])) for r in res}
        for d in extra:
            if (d["store"], str(d["store_id"])) not in seen:
                res.append({**d, "kind": "dlc", "parent_key": tracker.game_key(store, game["store_id"]),
                            "parent_title": game["title"]})
    titles = {tracker.game_key(r["store"], r["store_id"]): r["title"] for r in res if r.get("kind") != "dlc"}
    for r in res:  # say which game each DLC is for, when we know
        if r.get("kind") != "dlc" or r.get("parent_title"):
            continue
        if r.get("parent_key") in titles:          # the store told us (Steam)
            r["parent_title"] = titles[r["parent_key"]]
        elif not r.get("parent_key") and game and is_dlc_of(r["title"], game["title"]):  # GOG / Xbox: by title
            r["parent_key"], r["parent_title"] = tracker.game_key(store, game["store_id"]), game["title"]
    return res[:40]


def cloud_store_search():
    """Run on GitHub when the phone searches Steam or GOG (those stores block phone web pages).
    Saves the results to search.json on the 'search-results' branch, keyed by the phone's request id."""
    term, store, req = (os.environ.get(k, "").strip() for k in ("SEARCH_TERM", "SEARCH_STORE", "SEARCH_REQUEST"))
    if store not in STORES or not term or not req:
        sys.exit("Missing search details")
    country = tracker.load()["settings"]["country"]
    try:
        out = {"results": search_with_dlc(store, term, country)}
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {e}", "results": []}
    out.update({"term": term, "store": store, "at": tracker.now_iso()})
    github_sync.save_search_result(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"], req, out)
    print(f"Search '{term}' on {store}: {len(out['results'])} results")


def sync_import_profiles():
    """Let the cloud import too: send the saved Steam/GOG profiles to GitHub as secrets."""
    repo = cloud_repo()
    if not repo:
        return
    s = tracker.load()["settings"]
    try:
        enabled = github_sync.set_import_profiles(repo, s.get("steam_profile"), s.get("gog_profile"))
    except Exception as e:
        tracker.log(f"ERROR saving import profiles to GitHub: {e}")
        return
    with tracker.editing() as d:
        d["settings"]["cloud_imports"] = enabled


def cloud_import():
    """Run on GitHub when you tap Import on the phone. Profiles come from secrets; the result file is
    public, so any profile name is scrubbed out of error messages."""
    result = {"at": tracker.now_iso()}
    for store, env, fn in (("steam", "STEAM_PROFILE", import_steam), ("gog", "GOG_PROFILE", import_gog)):
        profile = os.environ.get(env, "").strip()
        if not profile:
            continue
        try:
            r = fn(profile)
            result[store] = {k: r[k] for k in ("wishlist_size", "added", "already", "bought")}
        except Exception as e:
            msg = str(e)
            for part in re.split(r"[/:?#=&]+", profile):
                if len(part) > 2 and part.lower() not in ("https", "http", "www.gog.com", "steamcommunity.com", "id", "profiles"):
                    msg = msg.replace(part, "your profile")
            result[store] = {"error": msg}
    tracker._write(tracker.IMPORT_FILE, result)
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "GameSalesTracker/1.0"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _host_ok(self):
        # Blocks DNS-rebinding: only answer requests addressed to this machine.
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        if self.path in ("/", "/index.html"):
            with open(WEB, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if self.path in ("/icon.png", "/favicon.ico"):
            with open(os.path.join(os.path.dirname(WEB), "icon.png"), "rb") as f:
                return self._send(200, f.read(), "image/png")
        if self.path == "/api/state":
            return self._send(200, state())
        if self.path == "/api/ping":
            return self._send(200, {"app": "game-sales-tracker"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        # Requiring a JSON content type forces a CORS preflight, so other websites can't post here.
        if not self._host_ok() or not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            result = self.route(self.path, body)
            self._send(200, result)
        except (ValueError, KeyError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:
            tracker.log(f"ERROR {self.path}: {e!r}")
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def route(self, path, b):
        if path == "/api/search":
            store = STORES[b["store"]]
            term = (b.get("term") or "").strip()
            if not term:
                return {"results": []}
            have = {g["key"] for g in tracker.load()["games"]}
            res = search_with_dlc(b["store"], term, tracker.load()["settings"]["country"])
            for r in res:
                r["tracked"] = tracker.game_key(r["store"], r["store_id"]) in have
            return {"results": res}

        if path == "/api/add":
            item = b["item"]
            if item.get("store") not in STORES:
                raise ValueError("unknown store")
            tracker.add_games([item], target=_money(b.get("target")))
            return state()

        if path == "/api/update":
            with tracker.editing() as d:
                for g in d["games"]:
                    if g["key"] == b["key"]:
                        if "target_pct" in b:   # "alert at N% off"
                            g["target_pct"], g["target"] = _pct(b.get("target_pct")), None
                        else:
                            g["target"], g["target_pct"] = _money(b.get("target")), None
                        g["notified_price"] = None  # new target: allow a fresh alert
            return state()

        if path == "/api/bulk-target":
            # scope: "none" (games without a target), "better" (no target, or the new one is a deeper saving
            # than the current target), "all", or a list of keys; pct: number or "low" (each game's best-ever discount)
            scope, pct, changed = b.get("scope", "none"), b.get("pct"), 0
            keys = set(b.get("keys") or [])
            with tracker.editing() as d:
                for g in d["games"]:
                    if g.get("bought") or g.get("pending"):
                        continue
                    has_target = g.get("target") is not None or bool(g.get("target_pct"))
                    if scope == "none" and has_target:
                        continue
                    if scope == "keys" and g["key"] not in keys:
                        continue
                    new_pct = (g.get("low") or {}).get("pct") if pct == "low" else _pct(pct)
                    if not new_pct:
                        continue
                    if scope == "better" and has_target:
                        current = tracker.effective_target(g)
                        candidate = tracker.effective_target({**g, "target": None, "target_pct": new_pct})
                        if current is None or candidate is None or candidate >= current - 0.005:
                            continue  # what you set is already as good or better
                    g["target_pct"] = new_pct
                    g["target"], g["notified_price"] = None, None
                    changed += 1
            return {**state(pull=False), "result": {"changed": changed}}

        if path == "/api/bought":
            with tracker.editing() as d:
                for g in d["games"]:
                    if g["key"] == b["key"]:
                        g["bought"] = tracker.now_iso() if b.get("bought") else None
                        g["bought_reason"] = None
            return state()

        if path == "/api/remove":
            with tracker.editing() as d:
                d["games"] = [g for g in d["games"] if g["key"] != b["key"]]
            return state()

        if path == "/api/check":
            repo = cloud_repo()
            if repo:
                # GitHub sends the alerts; here we only refresh what's on screen
                github_sync.trigger_check(repo)
                github_sync.forget_status()
                res = tracker.check(send_notifications=False, match=False)  # store matching happens in the cloud
            else:
                res = tracker.check(send_notifications=True)
            hits = [g["title"] for g in tracker.load()["games"] if tracker.is_hit(g)] if repo else \
                   [g["title"] for g in res["hits"]]
            return {**state(pull=False), "result": {"checked": res["checked"], "errors": res["errors"],
                                                    "hits": hits, "cloud": bool(repo)}}

        if path == "/api/cloud-setup":
            repo = cloud_setup(b.get("name"))
            return {**state(pull=False), "result": {"repo": repo}}

        if path == "/api/cloud-disconnect":
            with tracker.editing() as d:
                d["settings"]["github_repo"] = ""
            return state()

        if path == "/api/cloud-publish":
            repo = cloud_repo()
            if not repo:
                raise ValueError("Not connected to GitHub")
            github_sync.publish_code(repo, tracker.load()["settings"]["check_hours"])
            return {"ok": True}

        if path == "/api/import-steam":
            res = import_steam(b["profile"])
            sync_import_profiles()
            return {**state(), "result": res}

        if path == "/api/import-gog":
            res = import_gog(b["profile"])
            sync_import_profiles()
            return {**state(), "result": res}

        if path == "/api/settings":
            with tracker.editing() as d:
                old_country = d["settings"]["country"]
                if b.get("country") in REGIONS:
                    d["settings"]["country"] = b["country"]
                if b.get("check_hours"):
                    d["settings"]["check_hours"] = max(1, min(24, int(b["check_hours"])))
                for k in ("phone_enabled", "desktop_enabled", "free_games"):
                    if k in b:
                        d["settings"][k] = bool(b[k])
                if b.get("digest") in ("daily", "weekly", "off"):
                    d["settings"]["digest"] = b["digest"]
                if b.get("new_topic") or (d["settings"]["phone_enabled"] and not d["settings"]["ntfy_topic"]):
                    d["settings"]["ntfy_topic"] = notify.new_topic()
                if b.get("ntfy_topic"):
                    t = b["ntfy_topic"].strip()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", t):
                        raise ValueError("Topic must be 8-64 letters, numbers, - or _")
                    d["settings"]["ntfy_topic"] = t
                if b.get("ntfy_server"):
                    s = b["ntfy_server"].strip().rstrip("/")
                    if not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", s):
                        raise ValueError("Server must be a web address like https://ntfy.sh")
                    d["settings"]["ntfy_server"] = s
                hours, country = d["settings"]["check_hours"], d["settings"]["country"]
                topic = d["settings"]["ntfy_topic"]
            repo = cloud_repo()
            if b.get("check_hours") and repo:
                github_sync.set_schedule(repo, hours)
            elif b.get("check_hours") and scheduler.status().get("installed"):
                scheduler.install(hours)
            if repo and (b.get("new_topic") or b.get("ntfy_topic")):
                github_sync.set_topic(repo, topic)  # keep the cloud check's secret in step
            if country != old_country:
                tracker.check(send_notifications=False)  # refresh prices in the new currency
            return state()

        if path == "/api/schedule":
            if b.get("enabled"):
                scheduler.install(tracker.load()["settings"]["check_hours"])
            else:
                scheduler.uninstall()
            return state()

        if path == "/api/test-notification":
            notify.toast("🎮 Test: Example Game hit your price!",
                         "Now £9.99 on Steam (75% off £39.99). Your target: £10.00",
                         "https://store.steampowered.com/")
            return {"ok": True}

        if path == "/api/test-phone":
            s = tracker.load()["settings"]
            if not s.get("ntfy_topic"):
                raise ValueError("Turn on phone notifications first")
            notify.phone(s["ntfy_topic"], "🎮 Test: Example Game hit your price!",
                         "Now £9.99 on Steam (75% off £39.99). Your target: £10.00. "
                         "Phone alerts are working!", "https://store.steampowered.com/", s.get("ntfy_server"))
            return {"ok": True}

        if path == "/api/quit":
            threading.Timer(0.3, self.server.shutdown).start()
            return {"ok": True}

        raise KeyError(f"unknown endpoint {path}")


def _pct(v):
    if v in (None, ""):
        return None
    v = round(float(str(v).rstrip("%")), 1)
    if not 0 < v < 100:
        raise ValueError("Percent off must be between 1 and 99")
    return v


def _money(v):
    if v in (None, ""):
        return None
    v = round(float(str(v).replace(",", "").lstrip("£$€")), 2)
    if v < 0:
        raise ValueError("Target price can't be negative")
    return v


def already_running():
    try:
        with socket.create_connection((HOST, PORT), timeout=1):
            return True
    except OSError:
        return False


def serve(open_browser=True):
    url = f"http://localhost:{PORT}/"
    if already_running():
        if open_browser:
            webbrowser.open(url)
        return
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Wishlist running at {url}  (close this window or click Quit in the app to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def main(argv):
    if "--check" in argv:
        try:
            res = tracker.check(send_notifications=True)
            print(f"Checked {res['checked']} game(s), {len(res['hits'])} new deal(s).")
            for e in res["errors"]:
                print("  error:", e)
        except Exception as e:
            tracker.log(f"ERROR during scheduled check: {e!r}")
            raise
    elif "--cloud-setup" in argv:
        i = argv.index("--cloud-setup")
        name = argv[i + 1] if len(argv) > i + 1 and not argv[i + 1].startswith("--") else None
        repo = cloud_setup(name)
        print(f"Done! Price checks now run on GitHub: https://github.com/{repo}/actions")
    elif "--test-push" in argv:  # run by the cloud workflow when you tap "Send test" in the web app
        errors = tracker.send_web_push("🎮 Wishlist notifications are on!",
                                       "You'll get an alert like this when a game hits your price.", None)
        print("Test push sent." if not errors else f"Problems: {errors}")
    elif "--store-search" in argv:  # run by the search workflow when you search Steam/GOG on the phone
        cloud_store_search()
    elif "--import" in argv:  # run by the cloud workflow when you tap Import on the phone
        r = cloud_import()
        print("Import:", {k: v for k, v in r.items() if k != "at"})
    elif "--sync-imports" in argv:
        sync_import_profiles()
        if cloud_repo():
            github_sync.push_wishlist(cloud_repo())  # upload now; this process exits straight after
        print("Cloud imports set up for:", tracker.load()["settings"]["cloud_imports"])
    elif "--web-app" in argv:
        repo = cloud_repo()
        if not repo:
            sys.exit("Not connected to GitHub yet. Run: python app.py --cloud-setup")
        url = github_sync.enable_web_app(repo, tracker.load()["settings"]["check_hours"])
        print(f"Web app: {url}  (GitHub Pages can take a minute or two to appear the first time)")
    elif "--publish" in argv:
        repo = cloud_repo()
        if not repo:
            sys.exit("Not connected to GitHub yet. Run: python app.py --cloud-setup")
        github_sync.publish_code(repo, tracker.load()["settings"]["check_hours"])
        print(f"Uploaded code to https://github.com/{repo}")
    elif "--test-toast" in argv:
        notify.toast("🎮 Test: Example Game hit your price!", "Now £9.99 on Steam (75% off £39.99)",
                     "https://store.steampowered.com/")
    else:
        serve(open_browser="--no-browser" not in argv)


if __name__ == "__main__":
    main(sys.argv[1:])
