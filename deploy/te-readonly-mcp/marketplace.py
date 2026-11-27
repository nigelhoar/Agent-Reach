"""Read-only UK marketplace public-page adapters.

Public SSR schemas informed by jnslmk/aliexpress-mcp and
omkarcloud/temu-scraper (MIT). Independent, dependency-free implementation:
no login, credential collection, undocumented signed calls, browser
impersonation, proxy rotation, or challenge bypass. Access refusals are final.
"""
from __future__ import annotations

import concurrent.futures
import json
import math
import re
import threading
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

PROVIDERS = ("aliexpress", "temu")
HOSTS = {
    "aliexpress": {"www.aliexpress.com", "aliexpress.com"},
    "temu": {"www.temu.com", "temu.com"},
}
MAX_BYTES = 4_000_000
CACHE_TTL = 300
MIN_INTERVAL = 5
BLOCK_COOLDOWN = 900
_cache = {}
_next = {}
_locks = {name: threading.Lock() for name in PROVIDERS}


class MarketError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def mapping(value):
    return value if isinstance(value, dict) else {}


def array(value):
    return value if isinstance(value, list) else []


def dig(value, *keys):
    for key in keys:
        value = mapping(value).get(key)
    return value


def short(value, length=500):
    return value.strip()[:length] if isinstance(value, str) and value.strip() else None


def number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) and n >= 0 else None
    except (ValueError, OverflowError):
        return None


def integer(value):
    n = number(value)
    return int(n) if n is not None and n.is_integer() else None


def currency(value):
    value = short(value, 3)
    return value.upper() if value and len(value) == 3 and value.isalpha() else None


def money(value, minor=False):
    n = number(value)
    return round(n / 100 if minor else n, 2) if n is not None else None


def product_id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    value = str(value)
    return value if re.fullmatch(r"[0-9]{6,24}", value) else None


def require_provider(provider):
    if provider not in PROVIDERS:
        raise ValueError("Unsupported marketplace")
    return provider


def require_id(value):
    value = product_id(value)
    if not value:
        raise ValueError("Expected numeric marketplace product ID")
    return value


def origin(value):
    value = short(value, 60)
    if not value:
        return None
    v = value.upper()
    if v in {"GB", "UK", "UNITED KINGDOM", "GREAT BRITAIN"}:
        return "GB"
    if re.fullmatch(r"[A-Z]{2}", v):
        return v
    return None


def shipping(origin_value=None, local=None):
    country = origin(origin_value)
    return {
        "ship_from_country": country,
        "uk_dispatch_verified": country == "GB" if country else None,
        "local_warehouse_reported": local if isinstance(local, bool) else None,
        "delivery_estimate": None,
        "shipping_price_gbp": None,
    }


def now():
    return datetime.now(timezone.utc).isoformat()


def link(provider, pid):
    if provider == "aliexpress":
        return f"https://www.aliexpress.com/item/{pid}.html"
    return f"https://www.temu.com/uk/goods.html?goods_id={pid}"


def public_url(provider, url):
    p = urlsplit(url)
    if (p.scheme != "https" or p.hostname not in HOSTS[provider]
            or p.username or p.password or p.port not in (None, 443)):
        raise MarketError("unsafe_redirect")
    return url


class RestrictedRedirect(HTTPRedirectHandler):
    def __init__(self, provider):
        self.provider = provider

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(self.provider, newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(provider, url):
    """Only fixed HTTPS marketplace hosts. Bound bytes, timeout, and requests."""
    public_url(provider, url)
    opener = build_opener(ProxyHandler({}), RestrictedRedirect(provider))
    headers = {
        "User-Agent": "AgentReach-PublicResearch/1.0",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-GB,en;q=0.9",
        "Accept-Encoding": "identity",
    }
    with _locks[provider]:
        if time.monotonic() < _next.get(provider, 0):
            raise MarketError("rate_limited")
        _next[provider] = time.monotonic() + MIN_INTERVAL
        try:
            with opener.open(Request(url, headers=headers), timeout=12) as response:
                public_url(provider, response.geturl())
                if response.headers.get_content_type() not in ("text/html", "application/xhtml+xml"):
                    raise MarketError("unexpected_content")
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise MarketError("response_too_large")
                return data.decode("utf-8", errors="replace")
        except HTTPError as exc:
            if exc.code in (401, 403, 429):
                _next[provider] = time.monotonic() + BLOCK_COOLDOWN
                raise MarketError("access_blocked" if exc.code != 429 else "rate_limited") from None
            if exc.code == 404:
                raise MarketError("not_found") from None
            raise MarketError("upstream_http_error") from None
        except (URLError, TimeoutError, OSError):
            raise MarketError("upstream_unavailable") from None


def read_json(html, pattern):
    for m in re.finditer(pattern, html):
        try:
            obj, _ = json.JSONDecoder().raw_decode(html[m.end():].lstrip())
            if isinstance(obj, dict):
                return obj
        except (ValueError, RecursionError):
            continue
    return None


def ali_data(html):
    # AliExpress embeds either {data:{...}} or an object following "data:".
    obj = read_json(html, r"_init_data_\s*=\s*")
    if isinstance(obj, dict):
        return mapping(obj.get("data")) or obj
    obj = read_json(html, r"_init_data_\s*=\s*\{\s*data\s*:\s*")
    if obj:
        return obj
    start, end = html.find("init-data-start"), html.find("init-data-end")
    if 0 <= start < end:
        return read_json(html[start:end], r"\bdata\s*:\s*")
    return None


def temu_store(html):
    obj = read_json(html, r"window\.rawData\s*=\s*")
    store = dig(obj, "store")
    if not isinstance(store, dict):
        raise MarketError("public_data_unavailable")
    code = integer(dig(store, "error", "errorCode"))
    if code in (54001, 40001, 40002, 40003):
        raise MarketError("access_blocked")
    if code == 49001:
        raise MarketError("not_found")
    if code:
        raise MarketError("upstream_error")
    return store


def record(provider, pid, title, amount, cur, **extra):
    return {
        "marketplace": provider, "id": pid, "title": short(title),
        "url": link(provider, pid), "price": amount,
        "currency": currency(cur), "price_basis": "listing_from_price",
        "stock": None, "shipping": shipping(), "variants": [],
        "partial": True, **extra,
    }


def parse_ali_search(html):
    data = ali_data(html)
    fields = dig(data, "root", "fields")
    raw = dig(fields, "mods", "itemList", "content")
    if not isinstance(raw, list):
        raise MarketError("public_data_unavailable")
    items = []
    for item in raw:
        pid = product_id(mapping(item).get("productId"))
        if not pid:
            continue
        sale = dig(item, "prices", "salePrice")
        title = mapping(item).get("title")
        if isinstance(title, dict):
            title = title.get("displayTitle") or title.get("seoTitle")
        items.append(record(
            "aliexpress", pid, title, money(dig(sale, "minPrice")),
            dig(sale, "currencyCode"), rating=number(dig(item, "evaluation", "starRating")),
            shipping=shipping(mapping(item).get("shipFromCountry")),
        ))
    if raw and not items:
        raise MarketError("schema_changed")
    return items


def parse_temu_search(html):
    store = temu_store(html)
    raw = store.get("goodsList")
    if store.get("hasSearchResults") is False and store.get("contactInfo"):
        return []
    if not isinstance(raw, list) or not raw:
        raise MarketError("public_data_unavailable")
    items = []
    for entry in raw:
        item = mapping(mapping(entry).get("data")) or mapping(entry)
        pid = product_id(item.get("goodsId"))
        if not pid:
            continue
        info = mapping(item.get("priceInfo"))
        local = item.get("isLocalGoods")
        items.append(record(
            "temu", pid, item.get("title"), money(info.get("price"), minor=True),
            info.get("currency"), rating=number(dig(item, "comment", "goodsScore")),
            shipping=shipping(item.get("shipFromCountry"), local == 1 if local in (0, 1) else None),
        ))
    if not items:
        raise MarketError("schema_changed")
    return items


class LinkedData(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = False
        self.parts = []
        self.objects = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.active = True
            self.parts = []

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.active and tag == "script":
            self.active = False
            try:
                self.objects.append(json.loads("".join(self.parts)))
            except (ValueError, RecursionError):
                pass


def walk_ld(obj, depth=0):
    if depth > 5:
        return
    if isinstance(obj, dict):
        yield obj
        yield from walk_ld(obj.get("@graph"), depth + 1)
    elif isinstance(obj, list):
        for value in obj[:100]:
            yield from walk_ld(value, depth + 1)


def parse_ali_detail(html, pid):
    parser = LinkedData()
    parser.feed(html)
    for obj in walk_ld(parser.objects):
        if obj.get("@type") != "Product" or not short(obj.get("name")):
            continue
        offers = mapping(obj.get("offers"))
        value = offers.get("price", offers.get("lowPrice"))
        # An aggregate price is never an exact SKU price. Do not infer stock.
        return record("aliexpress", pid, obj["name"], money(value),
                      offers.get("priceCurrency"),
                      shipping=shipping(offers.get("shipsFromCountry")),
                      price_basis="unverified_product_offer")
    raise MarketError("public_data_unavailable")


def parse_temu_detail(html, pid):
    store = temu_store(html)
    goods = mapping(store.get("goods"))
    if product_id(goods.get("goodsId")) != pid:
        raise MarketError("product_identity_unverified")
    cur = currency(dig(store, "localInfo", "currency"))
    variants = []
    for sku in array(store.get("sku"))[:100]:
        sku = mapping(sku)
        sid = product_id(sku.get("skuId"))
        if not sid:
            continue
        variants.append({
            "id": sid,
            "options": [{"name": short(mapping(s).get("specKey"), 100),
                         "value": short(mapping(s).get("specValue"), 180)}
                        for s in array(sku.get("specs"))[:20]],
            "price": money(sku.get("salePrice"), minor=True), "currency": cur,
            "stock": integer(sku.get("stockQuantity")),
            "available": sku.get("isOnsale") == 1 if sku.get("isOnsale") in (0, 1) else None,
        })
    local = goods.get("isLocalGoods")
    delivery = mapping(store.get("delivery"))
    ship = shipping(goods.get("shipFromCountry"), local == 1 if local in (0, 1) else None)
    # The merchant's display text is not a numeric delivered-price quote.
    ship["delivery_summary"] = short(delivery.get("title"))
    return record("temu", pid, goods.get("goodsName"), money(goods.get("minOnSalePrice"), minor=True),
                  cur, variants=variants, shipping=ship,
                  price_basis="listing_from_price",
                  available=goods.get("isOnsale") == 1 and goods.get("status", 1) == 1
                  if goods.get("isOnsale") in (0, 1) else None)


def cached(provider, key, load):
    full = (provider, key)
    t = time.monotonic()
    old = _cache.get(full)
    if old and t - old[0] < CACHE_TTL:
        return old[1]
    try:
        value = load()
    except MarketError as exc:
        if exc.code == "access_blocked":
            _next[provider] = max(_next.get(provider, 0), t + BLOCK_COOLDOWN)
        raise
    if len(_cache) >= 128:
        _cache.pop(next(iter(_cache)), None)
    _cache[full] = (t, value)
    return value


def one_search(provider, query, limit, require_uk_dispatch):
    try:
        if provider == "aliexpress":
            slug = quote("-".join(query.split()), safe="-")
            url = "https://www.aliexpress.com/w/wholesale-" + slug + ".html?" + urlencode(
                {"shipToCountry": "GB", "currency": "GBP", "page": 1})
            parse = parse_ali_search
        else:
            url = "https://www.temu.com/uk/search_result.html?" + urlencode({"search_key": query})
            parse = parse_temu_search
        def load():
            return {"items": parse(fetch_page(provider, url)), "observed_at": now()}
        observation = cached(provider, ("search", query), load)
        unique = {i["id"]: i for i in observation["items"]}
        items = list(unique.values())
        verified = [i for i in items if i["shipping"]["uk_dispatch_verified"] is True]
        selected = verified if require_uk_dispatch else items
        return {"marketplace": provider, "status": "ok", "items": selected[:limit],
                "observed_at": observation["observed_at"], "unverified_dispatch_count": len(items) - len(verified),
                "note": "Requested UK market; currency and dispatch may be unknown. Listing prices are not SKU or delivered prices."}
    except MarketError as exc:
        return {"marketplace": provider, "status": exc.code, "items": []}


def search(query, marketplace="both", limit=8, require_uk_dispatch=False):
    query = query.strip()
    if not 2 <= len(query) <= 300:
        raise ValueError("Query must be 2-300 characters")
    if marketplace != "both":
        require_provider(marketplace)
    limit = max(1, min(int(limit), 8))
    providers = PROVIDERS if marketplace == "both" else (marketplace,)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(providers)) as pool:
        jobs = [pool.submit(one_search, p, query, limit, require_uk_dispatch) for p in providers]
        results = [job.result() for job in jobs]
    return {"ok": any(r["status"] == "ok" for r in results),
            "query": query, "requested_market": "GB",
            "require_uk_dispatch": require_uk_dispatch, "results": results}


def detail(provider, pid):
    require_provider(provider)
    pid = require_id(pid)
    try:
        parse = parse_ali_detail if provider == "aliexpress" else parse_temu_detail
        def load():
            return {"item": parse(fetch_page(provider, link(provider, pid)), pid),
                    "observed_at": now()}
        observation = cached(provider, ("detail", pid), load)
        return {"ok": True, "marketplace": provider, "requested_market": "GB", **observation}
    except MarketError as exc:
        return {"ok": False, "marketplace": provider, "status": exc.code, "id": pid}


def shipping_check(provider, pid):
    result = detail(provider, pid)
    if not result["ok"]:
        return result
    return {"ok": True, "marketplace": provider, "id": pid,
            "observed_at": result["observed_at"], "shipping": result["item"]["shipping"],
            "note": "Unknown dispatch is not UK dispatch. Confirm the selected variant and destination at checkout."}


def compare(query, marketplace="both", limit=8, require_uk_dispatch=False):
    result = search(query, marketplace, limit, require_uk_dispatch)
    rows = [item for r in result["results"] for item in r["items"]
            if item["currency"] == "GBP" and item["price"] is not None]
    return {"ok": result["ok"], "query": query, "marketplace_status": [
            {"marketplace": r["marketplace"], "status": r["status"]} for r in result["results"]],
            "indicative_listing_prices_gbp": sorted(rows, key=lambda i: i["price"]),
            "verified_delivered_prices": [],
            "note": "Indicative from-prices only, not comparable SKU prices or delivered totals. Shipping costs and stock require verification."}
