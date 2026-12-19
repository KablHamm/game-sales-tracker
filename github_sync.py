"""Run the price checks on GitHub Actions, so alerts keep coming when your PC is off.

Talks to GitHub through its web API using the GitHub CLI's login (`gh auth token`), so git itself isn't needed.
  - Your wishlist (data/wishlist.json) is uploaded whenever you change it in the app.
  - GitHub Actions checks prices on a schedule, sends phone alerts, and saves data/prices.json in the repo.
  - The app downloads the latest prices when you open it.
The ntfy topic is stored as an encrypted repository secret (NTFY_TOPIC), never in a file.
"""
import base64
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import tracker

API = "https://api.github.com"
BASE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = ".github/workflows/price-check.yml"
CODE_FILES = ["app.py", "stores.py", "tracker.py", "notify.py", "scheduler.py", "github_sync.py", "extras.py",
              "web/index.html", "web/icon.png", "icon.ico", "README.md", "Wishlist.bat", ".gitignore",
              # the phone web app, served by GitHub Pages from /docs
              "docs/index.html", "docs/sw.js", "docs/manifest.webmanifest", "docs/config.json",
              "docs/icon-192.png", "docs/icon-512.png", "docs/badge.png", "docs/.nojekyll"]
# files from older versions to delete from the repo when publishing
REMOVED_FILES = ["Game Sales Tracker.bat"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

class _Flag:
    """'Wishlist has changes GitHub doesn't have yet'. Kept on disk so it survives closing the app."""
    path = os.path.join(BASE, "data", ".unsynced")

    def set(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        open(self.path, "w").close()

    def clear(self):
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass

    def is_set(self):
        return os.path.exists(self.path)


_token = None
_push_lock = threading.Lock()
_pending = _Flag()
_last_pull = 0.0
_status_cache = (0.0, None)


class GitHubError(Exception):
    pass


def _gh(*args, input_text=None):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, input=input_text,
                       timeout=60, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise GitHubError((r.stderr or r.stdout).strip() or f"gh {args[0]} failed")
    return r.stdout.strip()


def token():
    global _token
    if not _token:
        try:
            _token = _gh("auth", "token")
        except FileNotFoundError:
            raise GitHubError("The GitHub CLI (gh) isn't installed. Get it from https://cli.github.com")
        except GitHubError:
            raise GitHubError("Not signed in to GitHub. Run 'gh auth login' in a terminal first.")
    return _token


def api(method, path, body=None):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token()}",
                                          "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28",
                                          "User-Agent": "GameSalesTracker/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("message", "")
        except Exception:
            msg = ""
        err = GitHubError(f"GitHub {e.code}: {msg or e.reason}")
        err.code = e.code
        raise err


# ------------------------------------------------------------------ files
def get_file(repo, path):
    """Returns (bytes, sha), or (None, None) if the file doesn't exist."""
    try:
        d = api("GET", f"/repos/{repo}/contents/{urllib.parse.quote(path)}")
    except GitHubError as e:
        if getattr(e, "code", None) == 404:
            return None, None
        raise
    return base64.b64decode(d["content"]), d["sha"]


def put_file(repo, path, content, message):
    for attempt in range(4):
        _, sha = get_file(repo, path)
        body = {"message": message, "content": base64.b64encode(content).decode()}
        if sha:
            body["sha"] = sha
        try:
            return api("PUT", f"/repos/{repo}/contents/{urllib.parse.quote(path)}", body)
        except GitHubError as e:
            if getattr(e, "code", None) in (409, 422) and attempt < 3:  # someone else committed; retry
                time.sleep(1.5)
                continue
            raise


def _local(path):
    with open(os.path.join(BASE, path), "rb") as f:
        return f.read()


def push_wishlist(repo):
    """Upload data/wishlist.json (runs in the background after every change)."""
    with _push_lock:
        try:
            for _ in range(5):
                content = _local("data/wishlist.json")
                put_file(repo, "data/wishlist.json", content, "Update wishlist")
                if _local("data/wishlist.json") == content:  # no newer edit arrived meanwhile
                    break
            _pending.clear()  # only once GitHub has the latest version
            tracker.log("Uploaded wishlist to GitHub")
        except Exception as e:
            tracker.log(f"ERROR uploading wishlist to GitHub: {e}")


def push_async(repo):
    _pending.set()
    threading.Thread(target=push_wishlist, args=(repo,), daemon=True).start()


def retry_pending(repo):
    """Re-send an upload that failed earlier (e.g. you were offline)."""
    if _pending.is_set() and not _push_lock.locked():
        push_async(repo)


def pull(repo, force=False):
    """Download the latest prices (and wishlist, unless you have unsent changes). At most once a minute."""
    global _last_pull
    if not force and time.time() - _last_pull < 60:
        return
    _last_pull = time.time()
    prices, _ = get_file(repo, "data/prices.json")
    wishlist, _ = (None, None) if _pending.is_set() else get_file(repo, "data/wishlist.json")
    with tracker.locked():
        if prices is not None:
            remote = json.loads(prices)
            local = tracker._read(tracker.PRICES_FILE)
            # keep prices for games added here that the cloud hasn't checked yet
            for key, p in local.get("prices", {}).items():
                remote.setdefault("prices", {}).setdefault(key, p)
            tracker._write(tracker.PRICES_FILE, remote)
        # never replace edits made here that haven't reached GitHub yet
        if wishlist is not None and not _pending.is_set():
            tracker._write(tracker.WISHLIST_FILE, json.loads(wishlist))
    try:
        free, _ = get_file(repo, "data/giveaways.json")
        if free is not None:
            tracker._write(tracker.GIVEAWAYS_FILE, json.loads(free))
    except Exception:
        pass


# ------------------------------------------------------------------ workflow
def web_app_url(repo):
    owner, name = repo.split("/")
    return f"https://{owner.lower()}.github.io/{name}/"


def workflow_yaml(hours, repo):
    hours = int(hours)
    cron = "23 8 * * *" if hours >= 24 else ("23 * * * *" if hours <= 1 else f"23 */{hours} * * *")
    return f"""name: Price check

on:
  schedule:
    - cron: "{cron}"   # every {hours} hour(s), UTC
  workflow_dispatch:     # lets the apps start a check on demand
    inputs:
      test_push:
        description: "Only send a test notification to phones"
        type: boolean
        default: false
      import_wishlists:
        description: "Import Steam and GOG wishlists first"
        type: boolean
        default: false

permissions:
  contents: write

concurrency:
  group: price-check

jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Install push library
        run: pip install --quiet --disable-pip-version-check "pywebpush>=2,<3"
      - name: Check prices and send alerts
        env:
          NTFY_TOPIC: ${{{{ secrets.NTFY_TOPIC }}}}
          NTFY_SERVER: ${{{{ vars.NTFY_SERVER }}}}
          VAPID_PRIVATE_KEY: ${{{{ secrets.VAPID_PRIVATE_KEY }}}}
          WEB_APP_URL: {web_app_url(repo)}
          TEST_PUSH: ${{{{ inputs.test_push }}}}
          IMPORT_WISHLISTS: ${{{{ inputs.import_wishlists }}}}
          STEAM_PROFILE: ${{{{ secrets.STEAM_PROFILE }}}}
          GOG_PROFILE: ${{{{ secrets.GOG_PROFILE }}}}
          ITAD_API_KEY: ${{{{ secrets.ITAD_API_KEY }}}}
        run: |
          if [ "$TEST_PUSH" = "true" ]; then python app.py --test-push; exit 0; fi
          if [ "$IMPORT_WISHLISTS" = "true" ]; then python app.py --import; fi
          python app.py --check
      - name: Save prices
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add data/
          if git diff --cached --quiet; then echo "No changes"; exit 0; fi
          git commit -q -m "Price check $(date -u +'%Y-%m-%d %H:%M') UTC"
          for i in 1 2 3; do git pull -q --rebase && git push -q && exit 0; sleep 5; done
          exit 1
"""


SEARCH_WORKFLOW = ".github/workflows/search.yml"
SEARCH_BRANCH = "search-results"   # kept off main, so searches don't rebuild the web app or clutter history


def search_workflow_yaml():
    return """name: Store search

# Steam and GOG block searches from web pages, so the phone app asks GitHub to search for it.
on:
  workflow_dispatch:
    inputs:
      term:
        description: "Game name"
        required: true
        type: string
      store:
        description: "steam or gog"
        required: true
        type: string
      request:
        description: "Request id from the phone"
        required: true
        type: string

permissions:
  contents: write

jobs:
  search:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Search the store
        env:
          SEARCH_TERM: ${{ inputs.term }}
          SEARCH_STORE: ${{ inputs.store }}
          SEARCH_REQUEST: ${{ inputs.request }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: python app.py --store-search
"""


def save_search_result(repo, gh_token, request_id, result, keep=20):
    """Store one search result in search.json on the search-results branch (the latest 20 are kept)."""
    def call(method, path, body=None):
        req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json",
                                              "User-Agent": "GameSalesTracker/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    try:
        call("GET", f"/repos/{repo}/git/ref/heads/{SEARCH_BRANCH}")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        main = call("GET", f"/repos/{repo}")["default_branch"]
        sha = call("GET", f"/repos/{repo}/git/ref/heads/{main}")["object"]["sha"]
        call("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{SEARCH_BRANCH}", "sha": sha})
    for attempt in range(5):
        data, sha = {"searches": {}}, None
        try:
            f = call("GET", f"/repos/{repo}/contents/search.json?ref={SEARCH_BRANCH}")
            data, sha = json.loads(base64.b64decode(f["content"])), f["sha"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        searches = data.setdefault("searches", {})
        searches[request_id] = result
        for old in sorted(searches, key=lambda k: searches[k].get("at", ""))[:-keep]:
            searches.pop(old, None)
        body = {"message": f"Search: {result.get('term', '')[:40]}", "branch": SEARCH_BRANCH,
                "content": base64.b64encode((json.dumps(data, ensure_ascii=False) + "\n").encode()).decode()}
        if sha:
            body["sha"] = sha
        try:
            return call("PUT", f"/repos/{repo}/contents/search.json", body)
        except urllib.error.HTTPError as e:
            if e.code in (409, 422) and attempt < 4:
                time.sleep(1.5)
                continue
            raise


def set_schedule(repo, hours):
    put_file(repo, WORKFLOW, workflow_yaml(hours, repo).encode(), f"Check prices every {hours} hour(s)")


def set_import_profiles(repo, steam_profile, gog_profile):
    """Store wishlist profiles as encrypted secrets so the cloud can import them (the repo is public).
    Returns which stores are set up."""
    enabled = []
    for store, name, value in (("steam", "STEAM_PROFILE", steam_profile), ("gog", "GOG_PROFILE", gog_profile)):
        if value and value.strip():
            _gh("secret", "set", name, "--repo", repo, input_text=value.strip())
            enabled.append(store)
    return enabled


def set_topic(repo, topic):
    _gh("secret", "set", "NTFY_TOPIC", "--repo", repo, input_text=topic)


def trigger_check(repo):
    branch = api("GET", f"/repos/{repo}")["default_branch"]
    api("POST", f"/repos/{repo}/actions/workflows/price-check.yml/dispatches", {"ref": branch})


def status(repo):
    """Latest cloud run (cached for a minute)."""
    global _status_cache
    if time.time() - _status_cache[0] < 60 and _status_cache[1] and _status_cache[1]["repo"] == repo:
        return {**_status_cache[1], "pending_upload": _pending.is_set()}  # upload state is always live
    out = {"repo": repo, "url": f"https://github.com/{repo}", "pending_upload": _pending.is_set()}
    if os.path.exists(os.path.join(BASE, "docs", "config.json")):
        out["web_app"] = web_app_url(repo)
    try:
        subs, _ = get_file(repo, "data/subscribers.json")
        out["phones"] = len(json.loads(subs).get("subscriptions", [])) if subs else 0
    except Exception:
        pass
    try:
        runs = api("GET", f"/repos/{repo}/actions/workflows/price-check.yml/runs?per_page=1").get("workflow_runs", [])
        if runs:
            r = runs[0]
            out["last_run"] = {"status": r["status"], "conclusion": r["conclusion"],
                               "at": r["run_started_at"] or r["created_at"], "url": r["html_url"]}
    except Exception as e:
        out["error"] = str(e)
    _status_cache = (time.time(), out)
    return out


def forget_status():
    global _status_cache
    _status_cache = (0.0, None)


# ------------------------------------------------------------------ setup
def publish_code(repo, hours, include_data=False, message="Update Wishlist"):
    """Upload the app's code (and optionally your data) as a single commit."""
    info = api("GET", f"/repos/{repo}")
    branch = info["default_branch"]
    head = api("GET", f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
    base_tree = api("GET", f"/repos/{repo}/git/commits/{head}")["tree"]["sha"]
    files = {p: _local(p) for p in CODE_FILES if os.path.exists(os.path.join(BASE, p))}
    files[WORKFLOW] = workflow_yaml(hours, repo).encode()
    files[SEARCH_WORKFLOW] = search_workflow_yaml().encode()
    if include_data:
        for p in ("data/wishlist.json", "data/prices.json"):
            if os.path.exists(os.path.join(BASE, p)):
                files[p] = _local(p)
    tree = []
    for path, content in files.items():
        blob = api("POST", f"/repos/{repo}/git/blobs",
                   {"content": base64.b64encode(content).decode(), "encoding": "base64"})
        tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    for path in REMOVED_FILES:
        if get_file(repo, path)[0] is not None:
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": None})  # deletes it
    new_tree = api("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": tree})["sha"]
    commit = api("POST", f"/repos/{repo}/git/commits", {"message": message, "tree": new_tree, "parents": [head]})
    api("PATCH", f"/repos/{repo}/git/refs/heads/{branch}", {"sha": commit["sha"]})
    return commit["sha"]


def setup(name, hours, topic):
    """Create a private repo, upload everything, store the ntfy topic as a secret. Returns 'owner/name'."""
    login = api("GET", "/user")["login"]
    repo = f"{login}/{name}"
    try:
        api("GET", f"/repos/{repo}")
        exists = True
    except GitHubError as e:
        if getattr(e, "code", None) != 404:
            raise
        exists = False
    if not exists:
        api("POST", "/user/repos", {"name": name, "private": True, "auto_init": True,
                                     "description": "Wishlist: game price alerts"})
        for _ in range(10):  # the new repo's first commit can take a moment to appear
            try:
                api("GET", f"/repos/{repo}/git/ref/heads/main")
                break
            except GitHubError:
                time.sleep(1)
    elif not api("GET", f"/repos/{repo}").get("private"):
        raise GitHubError(f"{repo} already exists and is public. Pick another name so your wishlist stays private.")
    elif get_file(repo, "github_sync.py")[0] is None:
        raise GitHubError(f"You already have a repository called {repo}. Pick another name.")
    publish_code(repo, hours, include_data=True, message="Set up Wishlist")
    if topic:
        set_topic(repo, topic)
    forget_status()
    return repo


def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _secret_exists(repo, name):
    try:
        api("GET", f"/repos/{repo}/actions/secrets/{name}")
        return True
    except GitHubError as e:
        if getattr(e, "code", None) == 404:
            return False
        raise


def enable_web_app(repo, hours):
    """Turn on the phone web app: push-signing keys, public repo, GitHub Pages from /docs.
    Returns the web app's address."""
    cfg_path = os.path.join(BASE, "docs", "config.json")
    cfg = {}
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    if not cfg.get("vapidPublicKey") or not _secret_exists(repo, "VAPID_PRIVATE_KEY"):
        # VAPID keys sign the push messages. Private half -> GitHub secret; public half -> the web app.
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.generate_private_key(ec.SECP256R1())
        private = _b64url(key.private_numbers().private_value.to_bytes(32, "big"))
        public = _b64url(key.public_key().public_bytes(serialization.Encoding.X962,
                                                       serialization.PublicFormat.UncompressedPoint))
        _gh("secret", "set", "VAPID_PRIVATE_KEY", "--repo", repo, input_text=private)
        cfg["vapidPublicKey"] = public
    cfg.update({"repo": repo, "appUrl": web_app_url(repo)})
    with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, indent=1)
        f.write("\n")

    info = api("GET", f"/repos/{repo}")
    if info.get("private"):
        api("PATCH", f"/repos/{repo}", {"private": False})  # free GitHub Pages needs a public repo
    for attempt in range(6):  # GitHub can briefly answer 404 just after a visibility change
        try:
            publish_code(repo, hours, message="Add the Wishlist web app")
            break
        except GitHubError as e:
            if getattr(e, "code", None) != 404 or attempt == 5:
                raise
            time.sleep(5)
    source = {"source": {"branch": info["default_branch"], "path": "/docs"}}
    try:
        api("POST", f"/repos/{repo}/pages", source)
    except GitHubError as e:
        if getattr(e, "code", None) != 409:  # 409 = Pages already on
            raise
        api("PUT", f"/repos/{repo}/pages", source)
    forget_status()
    return web_app_url(repo)


def remove_ntfy(repo):
    try:
        api("DELETE", f"/repos/{repo}/actions/secrets/NTFY_TOPIC")
    except GitHubError as e:
        if getattr(e, "code", None) != 404:
            raise
