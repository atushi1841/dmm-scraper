"""
DMM.com Scraper — Core scraping logic.

Extracts product data from DMM.com (Japan's largest e-commerce + digital content site).
Categories: DVD, CD, electronics, books, games, and more.

Data sources: GA4 embedded JSON, JSON-LD, HTML tables, Open Graph meta tags.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import time
from dataclasses import dataclass, asdict
from typing import Any

import httpx

BASE_URL = "https://www.dmm.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja-JP,ja;q=0.9,en-US,en;q=0.5",
    "DNT": "1",
}
CRAWL_DELAY = 1.0
MAX_WORKERS = 8
MAX_RETRIES = 2

# Category definitions: label → (path_prefix, url_path_template)
CATEGORIES = {
    "dvd": {
        "name": "DVD",
        "list_url": "/mono/dvd/-/list/=/sort=ranking/",
        "detail_prefix": "/mono/dvd/-/detail/=/cid=",
    },
    "cd": {
        "name": "CD",
        "list_url": "/mono/cd/-/list/=/sort=ranking/",
        "detail_prefix": "/mono/cd/-/detail/=/cid=",
    },
    "dvd_ranking": {
        "name": "DVD Ranking",
        "list_url": "/mono/dvd/-/ranking/",
        "detail_prefix": "/mono/dvd/-/detail/=/cid=",
    },
}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip() if text else ""


@dataclass
class DMMItem:
    """Normalized DMM.com product data."""
    cid: str = ""
    title: str = ""
    category: str = ""
    category2: str = ""       # subcategory (e.g. gdvd, gcd)
    price_jpy: int | None = None
    shipping: str = ""
    maker: str = ""           # メーカー
    series: str = ""          # シリーズ
    genre: str = ""           # ジャンル
    release_date: str = ""    # 発売日
    cast: str = ""            # 出演者
    director: str = ""        # 監督
    runtime: str = ""         # 収録時間
    description: str = ""
    image_url: str = ""
    review_star_avg: float | None = None
    review_count: int | None = None
    url: str = ""
    scraped_at: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["scraped_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        return {k: v for k, v in d.items() if v is not None}


# ── HTTP ──

def create_session(proxy: str | None = None) -> httpx.Client:
    """Create HTTPX client for DMM.com. Uses provided proxy if given."""
    return httpx.Client(headers=HEADERS, follow_redirects=True, timeout=30, proxy=proxy)


def _retry_get(session: httpx.Client, url: str) -> httpx.Response | None:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(url)
            if resp.status_code == 200:
                return resp
            time.sleep(2 * attempt)
        except Exception:
            time.sleep(2 * attempt)
    return None


# ── Product Detail ──

def _parse_ga4_json(html: str) -> dict:
    """Extract GA4 embedded product JSON."""
    m = re.search(r'input[^>]*name="ga4SendProduct"[^>]*value="([^"]*)"', html)
    if not m:
        return {}
    raw = m.group(1).replace("&quot;", '"').replace("&#34;", '"').replace("&#x27;", "'")
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _parse_json_ld(html: str) -> dict:
    """Extract JSON-LD structured data."""
    m = re.search(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not m:
        return {}
    try:
        clean = m.group(1).replace("\n", " ").replace("\r", " ")
        return json.loads(clean)
    except Exception:
        return {}


def _parse_detail_table(html: str, item: DMMItem) -> DMMItem:
    """Parse the product detail table (発売日, メーカー, ジャンル, etc.)."""
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL)
    for row in rows:
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.DOTALL)
        if len(cells) < 2:
            continue
        key = _clean(re.sub(r"<[^>]+>", "", cells[0]))
        val = _clean(re.sub(r"<[^>]+>", "", cells[1]))
        val = val.replace("&nbsp;", " ").replace("&amp;", "&")

        if not key or key in (" ", ""):
            continue
        if "発売日" in key:
            item.release_date = val
        elif "メーカー" in key:
            item.maker = val
        elif "シリーズ" in key:
            item.series = val
        elif "ジャンル" in key:
            item.genre = val
        elif "出演者" in key:
            item.cast = val
        elif "監督" in key:
            item.director = val
        elif "収録時間" in key or ("収録" in key and "時間" in key):
            item.runtime = val

    return item


def scrape_detail(session: httpx.Client, cid: str, category: str = "dvd") -> DMMItem | None:
    """Scrape a single DMM product detail page."""
    cat_info = CATEGORIES.get(category, CATEGORIES["dvd"])
    url = f"{BASE_URL}{cat_info['detail_prefix']}{cid}/"

    resp = _retry_get(session, url)
    if not resp:
        return None
    html = resp.text

    item = DMMItem(cid=cid, url=url)

    # GA4 JSON (primary data source)
    ga4 = _parse_ga4_json(html)
    if ga4:
        item.title = ga4.get("item_name", "")
        item.category = ga4.get("item_category", "")
        item.category2 = ga4.get("item_category2", "")
        price_info = ga4.get("priceInfo", {})
        if isinstance(price_info, dict):
            item.price_jpy = price_info.get("price")
        item.shipping = ga4.get("mono_shipping_tier", "")

        reviews = ga4.get("review_star_avg")
        if reviews is not None:
            try:
                item.review_star_avg = float(reviews)
            except (ValueError, TypeError):
                pass
        rcount = ga4.get("review_comment_cnt")
        if rcount is not None:
            try:
                item.review_count = int(rcount)
            except (ValueError, TypeError):
                pass

    # JSON-LD (description fallback)
    ld = _parse_json_ld(html)
    if ld and not item.title:
        item.title = ld.get("name", "")
    if ld and not item.description:
        item.description = _clean(ld.get("description", ""))[:3000]

    # Open Graph meta tags (image fallback)
    if not item.image_url:
        og_img = re.search(r'<meta[^>]*property="og:image"[^>]*content="([^"]*)"', html)
        if og_img:
            item.image_url = og_img.group(1)

    # Title fallback
    if not item.title:
        og_title = re.search(r'<meta[^>]*property="og:title"[^>]*content="([^"]*)"', html)
        if og_title:
            item.title = og_title.group(1)

    # Description fallback
    if not item.description:
        og_desc = re.search(r'<meta[^>]*property="og:description"[^>]*content="([^"]*)"', html)
        if og_desc:
            item.description = _clean(og_desc.group(1))[:3000]

    # Detail table
    item = _parse_detail_table(html, item)

    return item


# ── Listing ──

def _extract_cids_from_html(html: str) -> list[str]:
    """Extract all unique CIDs from a listing/ranking page."""
    cids = re.findall(r"cid=([a-z0-9_]+)", html)
    return list(dict.fromkeys(cids))


def scrape_listing(session: httpx.Client, category: str = "dvd") -> list[str]:
    """Scrape a listing page and return all CIDs."""
    cat_info = CATEGORIES.get(category, CATEGORIES["dvd"])
    url = f"{BASE_URL}{cat_info['list_url']}"
    resp = _retry_get(session, url)
    if not resp:
        print(f"  [DBG] listing returned None for {url}")
        return []
    html = resp.text
    print(f"  [DBG] listing {resp.status_code} len={len(html)} first200={html[:200]}")
    return _extract_cids_from_html(html)


# ── Batch ──

def scrape_one(cid_and_cat: tuple[str, str], proxy: str | None = None) -> DMMItem | None:
    """Thread-safe wrapper for concurrent scraping."""
    cid, category = cid_and_cat
    session = create_session(proxy)
    return scrape_detail(session, cid, category)


def scrape_many(cids: list[str], category: str, max_results: int, proxy: str | None = None) -> list[DMMItem]:
    """Batch scrape products in parallel."""
    if not cids:
        return []
    ids = cids[:max_results]
    results: list[DMMItem] = []
    params = [(cid, category) for cid in ids]

    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        fut_map = {pool.submit(scrape_one, p, proxy): p for p in params}
        for future in concurrent.futures.as_completed(fut_map):
            item = future.result()
            if item:
                results.append(item)
            time.sleep(CRAWL_DELAY / MAX_WORKERS)

    by_id = {r.cid: r for r in results}
    return [by_id[cid] for cid in ids if cid in by_id]


# ── Public API ──

def scrape_category(
    category: str = "dvd",
    max_results: int = 50,
    proxy: str | None = None,
) -> list[DMMItem]:
    """Scrape a DMM category ranking and return product details."""
    session = create_session(proxy)
    cids = scrape_listing(session, category)
    return scrape_many(cids, category, max_results, proxy=proxy)


def scrape_product_ids(cids: list[str], category: str = "dvd", proxy: str | None = None) -> list[DMMItem]:
    """Scrape specific product CIDs."""
    return scrape_many([c.strip() for c in cids if c.strip()], category, len(cids), proxy=proxy)
