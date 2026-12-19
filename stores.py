"""Store adapters for Steam, GOG and Xbox / Microsoft Store.

Each adapter can search for games and fetch current prices for a batch of IDs.
Every price comes back as a dict:
    {"price": float|None, "base_price": float|None, "discount": int, "currency": str}
Only public, no-login endpoints are used.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) GameSalesTracker/1.0"

# Region settings: country code -> currency, Xbox locale
REGIONS = {
    "GB": {"currency": "GBP", "locale": "en-GB", "name": "United Kingdom (£)"},
    "US": {"currency": "USD", "locale": "en-US", "name": "United States ($)"},
    "IE": {"currency": "EUR", "locale": "en-IE", "name": "Ireland (€)"},
    "DE": {"currency": "EUR", "locale": "de-DE", "name": "Germany (€)"},
    "CA": {"currency": "CAD", "locale": "en-CA", "name": "Canada ($)"},
    "AU": {"currency": "AUD", "locale": "en-AU", "name": "Australia ($)"},
}


STEAM_GAME, STEAM_DLC = 0, 4   # Steam item types (11 = soundtrack)


def _simple(t):
    """Lower-case words only, for 'does this DLC title start with the game's title?'"""
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"[™®©]", "", (t or "").lower())).strip()


def is_dlc_of(dlc_title, game_title):
    d, g = _simple(dlc_title), _simple(game_title)
    return bool(g) and d.startswith(g + " ") and d != g


def region(country):
    return REGIONS.get(country, REGIONS["GB"])


def _get(url, as_json=True):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=25) as r:
        body = r.read().decode("utf-8", "replace")
    return json.loads(body) if as_json else body


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _no_price(currency):
    return {"price": None, "base_price": None, "discount": 0, "currency": currency}


# --------------------------------------------------------------------------- Steam
class Steam:
    key = "steam"
    name = "Steam"

    @staticmethod
    def url(store_id, country="GB"):
        return f"https://store.steampowered.com/app/{store_id}/"

    @staticmethod
    def _items(appids, country):
        """IStoreBrowseService/GetItems: names, images and prices in one batched call."""
        out = {}
        for batch in _chunks([int(a) for a in appids], 50):
            payload = {
                "ids": [{"appid": a} for a in batch],
                "context": {"language": "english", "country_code": country},
                "data_request": {"include_assets": True, "include_related_items": True},
            }
            url = ("https://api.steampowered.com/IStoreBrowseService/GetItems/v1/?input_json="
                   + urllib.parse.quote(json.dumps(payload)))
            data = _get(url)
            for it in data.get("response", {}).get("store_items", []):
                out[str(it.get("appid") or it.get("id"))] = it
        return out

    @staticmethod
    def _parse(it, currency):
        p = _no_price(currency)
        opt = it.get("best_purchase_option")
        if opt and opt.get("final_price_in_cents") is not None:
            final = int(opt["final_price_in_cents"]) / 100
            orig = opt.get("original_price_in_cents")
            p["price"] = final
            p["base_price"] = int(orig) / 100 if orig else final
            p["discount"] = int(opt.get("discount_pct") or 0)
        elif it.get("is_free"):
            p["price"] = p["base_price"] = 0.0
        if it.get("type") == STEAM_DLC:  # remember it's DLC (and for which game) even if added by link/search
            p["kind"] = "dlc"
            parent = (it.get("related_items") or {}).get("parent_appid")
            if parent:
                p["parent_key"] = f"steam:{parent}"
        return p

    @staticmethod
    def _image(it):
        a = it.get("assets") or {}
        fmt, header = a.get("asset_url_format"), a.get("header")
        if fmt and header:
            return "https://shared.akamai.steamstatic.com/store_item_assets/" + fmt.replace("${FILENAME}", header)
        return f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{it.get('appid')}/header.jpg"

    @classmethod
    def prices(cls, ids, country):
        cur = region(country)["currency"]
        items = cls._items(ids, country)
        return {i: cls._parse(items[i], cur) if i in items else None for i in map(str, ids)}

    @classmethod
    def details(cls, ids, country):
        """Title, image and price for each app id."""
        cur = region(country)["currency"]
        items = cls._items(ids, country)
        out = {}
        for i, it in items.items():
            if it.get("success") != 1:
                continue
            out[i] = {"store": "steam", "store_id": i, "title": it.get("name") or f"App {i}",
                      "image": cls._image(it), "url": cls.url(i), "steam_type": it.get("type"), **cls._parse(it, cur)}
        return out

    @classmethod
    def search(cls, term, country):
        m = re.search(r"store\.steampowered\.com/app/(\d+)", term) or re.fullmatch(r"\s*(\d{2,9})\s*", term)
        if m:
            return list(cls.details([m.group(1)], country).values())
        data = _get("https://store.steampowered.com/api/storesearch/?l=english&cc="
                    + country + "&term=" + urllib.parse.quote(term))
        ids = [str(x["id"]) for x in data.get("items", []) if x.get("type") == "app"][:12]
        det = cls.details(ids, country) if ids else {}
        # games and DLC; leave out soundtracks, videos and tools
        return [det[i] for i in ids if i in det and det[i].get("steam_type") in (STEAM_GAME, STEAM_DLC, None)]

    @classmethod
    def dlc_for(cls, appid, country):
        """A game's DLC (not soundtracks), with prices."""
        d = _get(f"https://store.steampowered.com/api/appdetails?appids={appid}&cc={country}&filters=basic")
        ids = [str(x) for x in (((d or {}).get(str(appid)) or {}).get("data") or {}).get("dlc", [])][:60]
        det = cls.details(ids, country) if ids else {}
        return [{**det[i], "kind": "dlc", "parent_key": f"steam:{appid}"} for i in ids
                if i in det and det[i].get("steam_type") == STEAM_DLC]

    @staticmethod
    def resolve_steamid(profile):
        """Accept a SteamID64, a profile URL (/profiles/<id> or /id/<name>) or a custom name."""
        profile = profile.strip()
        m = re.search(r"(7656119\d{10})", profile)
        if m:
            return m.group(1)
        m = re.search(r"steamcommunity\.com/id/([^/?#]+)", profile)
        vanity = m.group(1) if m else profile.strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,64}", vanity):
            raise ValueError("That doesn't look like a Steam profile link, ID or custom URL name.")
        xml = _get(f"https://steamcommunity.com/id/{urllib.parse.quote(vanity)}/?xml=1", as_json=False)
        try:
            node = ET.fromstring(xml).find("steamID64")
        except ET.ParseError:
            node = None
        if node is None or not (node.text or "").strip():
            raise ValueError(f"Couldn't find a Steam profile called '{vanity}'.")
        return node.text.strip()

    @staticmethod
    def wishlist_appids(steamid):
        data = _get(f"https://api.steampowered.com/IWishlistService/GetWishlist/v1/?steamid={steamid}")
        items = data.get("response", {}).get("items")
        if items is None:
            raise ValueError("Steam returned no wishlist. Make sure your profile's 'Game details' "
                             "privacy setting is Public (Steam > Edit Profile > Privacy Settings).")
        return [str(x["appid"]) for x in items]


# --------------------------------------------------------------------------- GOG
class GOG:
    key = "gog"
    name = "GOG"

    @staticmethod
    def url(slug_or_id, country="GB"):
        return f"https://www.gog.com/en/game/{slug_or_id}"

    @staticmethod
    def _catalog(query, country, limit=12, types="game,pack,dlc"):
        cur = region(country)["currency"]
        url = ("https://catalog.gog.com/v1/catalog?limit=%d&order=desc:score&locale=en-US&countryCode=%s"
               "&currencyCode=%s&productType=in:%s&query=like:%s"
               % (limit, country, cur, types, urllib.parse.quote(query)))
        return _get(url).get("products", [])

    @classmethod
    def dlc_for(cls, title, country):
        """GOG doesn't list a game's DLC directly, so find DLC whose title starts with the game's title."""
        cur = region(country)["currency"]
        try:
            found = cls._catalog(re.sub(r"[™®©]", "", title), country, 48, "dlc")
        except urllib.error.HTTPError as e:
            if e.code == 400:
                return []
            raise
        return [cls._from_catalog(p, cur) for p in found if is_dlc_of(p.get("title"), title)]

    @staticmethod
    def _from_catalog(p, currency):
        price = p.get("price") or {}
        fm, bm = price.get("finalMoney") or {}, price.get("baseMoney") or {}
        final = float(fm["amount"]) if fm.get("amount") is not None else None
        base = float(bm["amount"]) if bm.get("amount") is not None else final
        disc = 0
        if final is not None and base:
            disc = round((1 - final / base) * 100)
        return {"store": "gog", "store_id": str(p["id"]), "title": p.get("title"),
                "image": p.get("coverHorizontal"), "url": GOG.url(p.get("slug")),
                "price": final, "base_price": base, "discount": max(disc, 0),
                "currency": fm.get("currency") or currency,
                **({"kind": "dlc"} if p.get("productType") == "dlc" else {})}

    @classmethod
    def search(cls, term, country, limit=12):
        cur = region(country)["currency"]
        m = re.search(r"gog\.com/(?:[a-z]{2}/)?game/([a-z0-9_]+)", term)
        if m:  # a pasted store link: read the product id from the page, then look it up
            slug = m.group(1)
            html = _get(f"https://www.gog.com/en/game/{slug}", as_json=False)
            idm = re.search(r'card-product="(\d+)"', html) or re.search(r'productId:\s*"(\d+)"', html)
            if not idm:
                return []
            pid = idm.group(1)
            title_m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
            img_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
            title = title_m.group(1) if title_m else slug.replace("_", " ").title()
            title = re.sub(r"\s*(-|\|)?\s*(on\s+)?GOG\.com\s*$", "", title, flags=re.I)
            title = re.sub(r"\s*[-–]?\s*\d+%\s*off\s*$", "", title, flags=re.I).strip()
            # prefer the catalog entry (nicer image + title) if a title search finds it
            for p in cls._catalog(title, country, 24):
                if str(p["id"]) == pid:
                    return [cls._from_catalog(p, cur)]
            price = cls.prices([pid], country).get(pid) or _no_price(cur)
            return [{"store": "gog", "store_id": pid, "title": title,
                     "image": img_m.group(1) if img_m else None, "url": cls.url(slug), **price}]
        try:
            return [cls._from_catalog(p, cur) for p in cls._catalog(term, country, limit)]
        except urllib.error.HTTPError as e:
            if e.code == 400:  # GOG's search rejects some word combinations; treat as "nothing found"
                return []
            raise

    @staticmethod
    def wishlist(profile, country):
        """Games on a public GOG wishlist (gog.com/u/<name>/wishlist). GOG embeds the list in the page."""
        profile = profile.strip()
        m = re.search(r"gog\.com/(?:[a-z]{2}/)?u/([^/?#]+)", profile)
        name = m.group(1) if m else profile.strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{2,64}", name):
            raise ValueError("That doesn't look like a GOG username or profile link.")
        games, total = {}, None
        for page in range(1, 41):
            try:
                html = _get(f"https://www.gog.com/u/{urllib.parse.quote(name)}/wishlist?page={page}", as_json=False)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise ValueError(f"Couldn't find a GOG user called '{name}'.")
                raise
            m = re.search(r"gogData\s*=\s*\{", html)
            if not m:
                raise ValueError(f"Couldn't see {name}'s GOG wishlist. On GOG, set your wishlist's privacy to "
                                 "Public (Account settings > Privacy).")
            data, _ = json.JSONDecoder().raw_decode(html, m.end() - 1)
            total = data.get("totalProducts", total)
            for p in data.get("products") or []:
                if p.get("id"):
                    img = p.get("image")
                    games[str(p["id"])] = {"store": "gog", "store_id": str(p["id"]), "title": p.get("title"),
                                           "image": f"https:{img}_product_tile_398.jpg" if img else None,
                                           "url": "https://www.gog.com" + p["url"] if p.get("url") else GOG.url(p["id"])}
            if data.get("page", page) != page or page >= (data.get("totalPages") or 1):
                break
        if total and not games:
            raise ValueError("GOG says the wishlist has games but didn't show them. Is it set to Public?")
        prices = GOG.prices(list(games), country) if games else {}
        cur = region(country)["currency"]
        return [{**g, **(prices.get(i) or _no_price(cur))} for i, g in games.items()], total or len(games)

    @staticmethod
    def prices(ids, country):
        cur = region(country)["currency"]
        out = {str(i): None for i in ids}
        for batch in _chunks([str(i) for i in ids], 40):
            data = _get("https://api.gog.com/products/prices?ids=%s&countryCode=%s&currency=%s"
                        % (",".join(batch), country, cur))
            for item in data.get("_embedded", {}).get("items", []):
                emb = item.get("_embedded", {})
                pid = str(emb.get("product", {}).get("id"))
                for pr in emb.get("prices", []):
                    if pr.get("currency", {}).get("code") != cur:
                        continue
                    final = int(pr["finalPrice"].split()[0]) / 100
                    base = int(pr["basePrice"].split()[0]) / 100
                    disc = round((1 - final / base) * 100) if base else 0
                    out[pid] = {"price": final, "base_price": base, "discount": max(disc, 0), "currency": cur}
        return out


# --------------------------------------------------------------------------- Xbox
class Xbox:
    key = "xbox"
    name = "Xbox / Microsoft Store"

    @staticmethod
    def url(store_id, country="GB", title=None):
        slug = re.sub(r"[^a-z0-9]+", "-", (title or "game").lower()).strip("-") or "game"
        return f"https://www.xbox.com/{region(country)['locale']}/games/store/{slug}/{store_id}"

    @staticmethod
    def _products(ids, country):
        loc = region(country)["locale"]
        out = {}
        for batch in _chunks([i.upper() for i in ids], 20):
            data = _get("https://displaycatalog.mp.microsoft.com/v7.0/products?bigIds=%s&market=%s&languages=%s"
                        % (",".join(batch), country, loc))
            for p in data.get("Products", []):
                out[p["ProductId"].upper()] = p
        return out

    @staticmethod
    def _parse(p, currency):
        """Cheapest real purchase option. Skips Game Pass upsells, which show as £0 and need a subscription."""
        best = None
        for sku in p.get("DisplaySkuAvailabilities", []):
            for a in sku.get("Availabilities", []):
                if "Purchase" not in (a.get("Actions") or []) or a.get("RemediationRequired"):
                    continue
                pr = (a.get("OrderManagementData") or {}).get("Price") or {}
                if pr.get("CurrencyCode") != currency or pr.get("ListPrice") is None:
                    continue
                lp, msrp = float(pr["ListPrice"]), float(pr.get("MSRP") or pr["ListPrice"])
                if best is None or lp < best[0]:
                    best = (lp, max(msrp, lp))
        if best is None:
            return _no_price(currency)
        lp, msrp = best
        disc = round((1 - lp / msrp) * 100) if msrp else 0
        return {"price": lp, "base_price": msrp, "discount": max(disc, 0), "currency": currency}

    @staticmethod
    def _image(p):
        imgs = (p.get("LocalizedProperties") or [{}])[0].get("Images", [])
        for purpose in ("SuperHeroArt", "TitledHeroArt", "BoxArt", "Poster", "Logo"):
            for i in imgs:
                if i.get("ImagePurpose") == purpose and i.get("Uri"):
                    uri = i["Uri"]
                    return ("https:" + uri if uri.startswith("//") else uri) + "?w=460"
        return None

    @staticmethod
    def _platforms(p):
        names = set()
        for s in p.get("DisplaySkuAvailabilities", []):
            for pkg in ((s.get("Sku") or {}).get("Properties") or {}).get("Packages") or []:
                for dep in pkg.get("PlatformDependencies") or []:
                    names.add(dep.get("PlatformName"))
        # Windows.Desktop = playable on PC; Windows.Xbox = console
        return {"pc": "Windows.Desktop" in names or "Windows.Universal" in names, "console": "Windows.Xbox" in names}

    @classmethod
    def details(cls, ids, country):
        cur = region(country)["currency"]
        out = {}
        for pid, p in cls._products(ids, country).items():
            title = (p.get("LocalizedProperties") or [{}])[0].get("ProductTitle") or pid
            kind = {"kind": "dlc"} if (p.get("ProductType") or "Game") not in ("Game", "Application") else {}
            out[pid] = {"store": "xbox", "store_id": pid, "title": title, "image": cls._image(p),
                        "url": cls.url(pid, country, title), **kind, **cls._platforms(p), **cls._parse(p, cur)}
        return out

    @classmethod
    def dlc_for(cls, title, country):
        """Add-ons whose title starts with the game's title."""
        return [r for r in cls.search(re.sub(r"[™®©]", "", title), country)
                if r.get("kind") == "dlc" and is_dlc_of(r["title"], title)]

    @classmethod
    def prices(cls, ids, country):
        cur = region(country)["currency"]
        prods = cls._products(ids, country)
        return {i: cls._parse(prods[i.upper()], cur) if i.upper() in prods else None for i in ids}

    @classmethod
    def search(cls, term, country):
        m = re.search(r"(?:xbox\.com|microsoft\.com)/.*?\b([0-9A-Za-z]{12})(?:[/?#]|$)", term) \
            or re.fullmatch(r"\s*(9[0-9A-Za-z]{11})\s*", term)
        if m:
            ids = [m.group(1).upper()]
        else:
            loc = region(country)["locale"]
            data = _get("https://displaycatalog.mp.microsoft.com/v7.0/productFamilies/autosuggest?market=%s"
                        "&languages=%s&productFamilyNames=Games&query=%s" % (country, loc, urllib.parse.quote(term)))
            ids = []
            for fam in data.get("Results", []):
                for p in fam.get("Products", []):
                    if p.get("ProductId") and p["ProductId"].upper() not in ids:
                        ids.append(p["ProductId"].upper())
            ids = ids[:10]
        det = cls.details(ids, country) if ids else {}
        return [det[i] for i in ids if i in det]


STORES = {"steam": Steam, "gog": GOG, "xbox": Xbox}
