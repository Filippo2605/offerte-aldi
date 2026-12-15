#!/usr/bin/env python3
"""Aldi Belgium offers scraper, feeding the "Offerte" web app.

Reads the public French offer pages of aldi.be (this week and next week) and the
two brochure pages, extracts every product tile, works out the discount,
translates names into Italian (see translate.py), saves everything to SQLite and
writes web/data/offers.json for the web app.

Only Python's standard library is used, so there is nothing to install.

Polite by design:
  * checks robots.txt before every page and skips anything disallowed;
  * fetches only four pages per run, waiting DELAY_SECONDS between requests;
  * never downloads brochure images (the brochure host forbids it in its
    robots.txt): the app links to Aldi's own brochure viewer instead;
  * sends an honest User-Agent;
  * keeps a copy of each page in data/raw/ so parsing can be re-run offline
    (--offline) without touching the site again.

Usage:
  python3 aldi_scraper.py                 # fetch, translate, save, print top 25
  python3 aldi_scraper.py --offline       # re-parse the saved pages only
  python3 aldi_scraper.py --no-translate  # use only translations already saved
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
import sys
import time
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from pathlib import Path

import translate

BASE = "https://www.aldi.be"
OFFER_PAGES = {
    "this_week": f"{BASE}/fr/offres.html",
    "next_week": f"{BASE}/fr/offres-de-la-semaine-prochaine.html",
}
BROCHURE_PAGES = {
    "this_week": f"{BASE}/fr/depliants/depliant-de-cette-semaine.html",
    "next_week": f"{BASE}/fr/depliants/le-depliant-de-la-semaine-prochaine.html",
}
USER_AGENT = "personal-deals-scraper/0.1 (personal, non-commercial use)"
DELAY_SECONDS = 5

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RAW = DATA / "raw"
DB_PATH = DATA / "deals.db"
WEB_JSON = ROOT / "web" / "data" / "offers.json"


# --------------------------------------------------------------------------- fetch

_robots: urllib.robotparser.RobotFileParser | None = None


def allowed_by_robots(url: str) -> bool:
    global _robots
    if _robots is None:
        _robots = urllib.robotparser.RobotFileParser(f"{BASE}/robots.txt")
        _robots.read()
    return _robots.can_fetch(USER_AGENT, url)


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Language": "fr-BE,fr;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


class Fetcher:
    """Fetches pages politely, or reads the saved copies with offline=True."""

    def __init__(self, offline: bool):
        self.offline = offline
        self.fetched = 0

    def get(self, name: str, url: str) -> str | None:
        raw_file = RAW / f"aldi_{name}.html"
        if self.offline:
            if not raw_file.exists():
                print(f"skip {name}: no saved page at {raw_file}", file=sys.stderr)
                return None
            return raw_file.read_text(encoding="utf-8")
        if not allowed_by_robots(url):
            print(f"skip {url}: disallowed by robots.txt", file=sys.stderr)
            return None
        if self.fetched:
            time.sleep(DELAY_SECONDS)
        self.fetched += 1
        print(f"fetching {url}", file=sys.stderr)
        page_html = fetch(url)
        raw_file.write_text(page_html, encoding="utf-8")
        return page_html


# --------------------------------------------------------------------------- parse

@dataclass
class Offer:
    page: str
    section: str
    valid_text: str
    product_id: str
    brand: str
    name: str
    price: float | None
    old_price: float | None
    promo_label: str
    unit: str
    base_price: str
    discount_pct: float | None
    url: str
    image: str
    # Filled in by translate.py
    name_it: str = ""
    section_it: str = ""
    valid_text_it: str = ""
    promo_label_it: str = ""
    unit_it: str = ""
    base_price_it: str = ""


def _text(fragment: str) -> str:
    """Strip tags and entities, collapse whitespace."""
    fragment = re.sub(r"<!--.*?-->", "", fragment, flags=re.S)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(fragment)).strip()


def _by_testid(tile: str, testid: str) -> str:
    m = re.search(rf'data-testid="{testid}"[^>]*>(.*?)</(?:span|p|h2|div)>', tile, re.S)
    return _text(m.group(1)) if m else ""


def _money(s: str) -> float | None:
    m = re.search(r"\d+(?:[.,]\d+)?", s)
    return float(m.group(0).replace(",", ".")) if m else None


def discount_from_label(label: str) -> float | None:
    """Turn Aldi's promo labels (French or Dutch) into an effective discount %.

    '-20%' -> 20, '1+1 GRATUIT' -> 50, '2+1 gratis' -> 33.3,
    '2e à -50%' / '2e aan -50%' -> 25 (half off one of two).
    """
    s = label.lower().replace(" ", "")
    if m := re.fullmatch(r"-(\d+)%", s):
        return float(m.group(1))
    if m := re.fullmatch(r"(\d+)\+(\d+)(?:gratuits?|gratis)", s):
        paid, free = int(m.group(1)), int(m.group(2))
        return round(100 * free / (paid + free), 1)
    if m := re.fullmatch(r"2(?:e|de|ème)(?:à|aan)-(\d+)%", s):
        return round(int(m.group(1)) / 2, 1)
    return None


def compute_discount(price, old_price, label) -> float | None:
    if price and old_price and old_price > price:
        return round(100 * (old_price - price) / old_price, 1)
    return discount_from_label(label)


SECTION_RE = re.compile(r"<h[12][^>]*>(.*?)</h[12]>", re.S)
TILE_SPLIT = re.compile(r'<div class="product-tile[ "]')
DATE_HINT = re.compile(r"\d{1,2}/\d{1,2}")
NEXT_DATA = re.compile(r'"__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)


def parse_offers(page_key: str, page_html: str) -> list[Offer]:
    # Headings give each group of tiles its name and, often, its validity dates.
    headings = []
    for m in SECTION_RE.finditer(page_html):
        if "product-name" in m.group(0):
            continue
        headings.append((m.start(), _text(m.group(1))))

    offers: list[Offer] = []
    seen: set[str] = set()
    positions = [m.start() for m in TILE_SPLIT.finditer(page_html)] + [len(page_html)]
    for start, end in zip(positions, positions[1:]):
        tile = page_html[start:end]
        link = re.search(r'href="(https://www\.aldi\.be/(?:fr/)?product/[^"]+?-(\d+)\.html)"', tile)
        if not link:
            continue
        url, pid = link.group(1), link.group(2)

        # Nearest heading above the tile = its section; the nearest one with a
        # date in it = its validity period.
        before = [h for h in headings if h[0] < start]
        section = before[-1][1] if before else ""
        dated = [h for h in before if DATE_HINT.search(h[1])]
        valid_text = dated[-1][1] if dated else ""

        price = _money(_by_testid(tile, "tag-current-price-amount"))
        old_price = _money(_by_testid(tile, "tag-cross-price-label"))
        label = _by_testid(tile, "tag-promo-label")
        img = re.search(r'contentUrl":"([^"]+)"', tile)

        key = f"{pid}|{section}"
        if key in seen:
            continue
        seen.add(key)
        offers.append(Offer(
            page=page_key,
            section=section,
            valid_text=valid_text,
            product_id=pid,
            brand=_by_testid(tile, "brand-name"),
            name=_by_testid(tile, "product-name"),
            price=price,
            old_price=old_price,
            promo_label=label,
            unit=_by_testid(tile, "tag-sales-unit"),
            base_price=_by_testid(tile, "tag-base-price"),
            discount_pct=compute_discount(price, old_price, label),
            url=url,
            image=img.group(1) if img else "",
        ))
    return offers


def parse_brochure(page_key: str, page_html: str) -> dict | None:
    """Read the brochure's official viewer link from the page's embedded data."""
    m = NEXT_DATA.search(page_html)
    if not m:
        return None
    try:
        page = json.loads(m.group(1))["props"]["pageProps"]["page"]
    except (KeyError, json.JSONDecodeError):
        return None
    link = page.get("link") or ""
    ident = re.search(r"/(\d{4}-[a-z]{2})/?$", link)
    if not link:
        return None
    return {
        "page": page_key,
        "id": ident.group(1) if ident else link,
        "url": link,
        "url_nl": re.sub(r"import-folder-fr/(\d{4})/(\d{4})-fr", r"import-folder/\1/\2-nl", link),
        "title": page.get("headline") or page.get("title") or "",
    }


# --------------------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    store        TEXT NOT NULL,
    scraped_at   TEXT NOT NULL,
    page         TEXT,
    section      TEXT,
    valid_text   TEXT,
    product_id   TEXT,
    brand        TEXT,
    name         TEXT,
    price        REAL,
    old_price    REAL,
    promo_label  TEXT,
    unit         TEXT,
    base_price   TEXT,
    discount_pct REAL,
    url          TEXT,
    image        TEXT,
    name_it      TEXT
);
CREATE INDEX IF NOT EXISTS idx_offers_run ON offers(store, scraped_at);
"""


def save(offers: list[Offer], scraped_at: str) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        cols = {r[1] for r in db.execute("PRAGMA table_info(offers)")}
        if cols and "name_it" not in cols:  # database from the first version
            db.execute("ALTER TABLE offers ADD COLUMN name_it TEXT")
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT INTO offers (store, scraped_at, page, section, valid_text, product_id,"
            " brand, name, price, old_price, promo_label, unit, base_price, discount_pct,"
            " url, image, name_it) VALUES (:store, :scraped_at, :page, :section, :valid_text,"
            " :product_id, :brand, :name, :price, :old_price, :promo_label, :unit,"
            " :base_price, :discount_pct, :url, :image, :name_it)",
            [{"store": "aldi_be", "scraped_at": scraped_at, **asdict(o)} for o in offers],
        )


def write_web_json(offers: list[Offer], brochures: list[dict], scraped_at: str) -> Path:
    WEB_JSON.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "store": "Aldi België / Belgique",
        "updated_at": scraped_at,
        "brochures": brochures,
        "offers": [
            {k: v for k, v in asdict(o).items()} for o in sorted(offers, key=sort_key)
        ],
    }
    WEB_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return WEB_JSON


# --------------------------------------------------------------------------- show

def sort_key(o: Offer):
    return (o.discount_pct is None, -(o.discount_pct or 0), o.name_it or o.name)


def print_top(offers: list[Offer], n: int) -> None:
    if n <= 0:
        return
    deals = sorted(offers, key=sort_key)[:n]
    print(f"\n{'sconto':>6}  {'prezzo':>7}  {'era':>7}  {'promo':<14} {'prodotto':<45} quando")
    print("-" * 110)
    for o in deals:
        disc = f"{o.discount_pct:.0f}%" if o.discount_pct is not None else "?"
        was = f"{o.old_price:.2f}" if o.old_price else ""
        price = f"{o.price:.2f}" if o.price is not None else "?"
        unit = o.unit_it or o.unit
        name = o.name_it or o.name
        name = (f"{name} ({unit})" if unit else name)[:45]
        print(f"{disc:>6}  {price:>7}  {was:>7}  {(o.promo_label_it or o.promo_label)[:14]:<14} "
              f"{name:<45} {(o.valid_text_it or o.valid_text)[:40]}")


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="parse the pages saved in data/raw/ instead of fetching")
    ap.add_argument("--top", type=int, default=25, help="how many deals to print (default 25, 0 for none)")
    ap.add_argument("--no-translate", action="store_true", help="use only translations already cached")
    ap.add_argument("--no-save", action="store_true", help="do not write to the database")
    args = ap.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    scraped_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    fetcher = Fetcher(args.offline)

    offers: list[Offer] = []
    for key, url in OFFER_PAGES.items():
        page_html = fetcher.get(f"fr_{key}", url)
        if page_html:
            found = parse_offers(key, page_html)
            print(f"{key}: {len(found)} offers", file=sys.stderr)
            offers.extend(found)

    brochures = []
    for key, url in BROCHURE_PAGES.items():
        page_html = fetcher.get(f"fr_brochure_{key}", url)
        if page_html and (b := parse_brochure(key, page_html)):
            brochures.append(b)
    print(f"brochures: {', '.join(b['id'] for b in brochures) or 'none found'}", file=sys.stderr)

    if not offers:
        print("No offers found. The page layout may have changed: check data/raw/.", file=sys.stderr)
        return 1

    stats = translate.translate_offers(offers, online=not args.no_translate)
    print(f"translations: {stats}", file=sys.stderr)

    if not args.no_save:
        save(offers, scraped_at)
        print(f"saved {len(offers)} offers to {DB_PATH}", file=sys.stderr)
    print(f"web data: {write_web_json(offers, brochures, scraped_at)}", file=sys.stderr)
    print_top(offers, args.top)
    return 0


if __name__ == "__main__":
    sys.exit(main())
