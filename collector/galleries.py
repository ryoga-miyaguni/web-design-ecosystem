"""Webデザインギャラリー4サイトから掲載サイトを集め、2か所以上に載ったサイトを「優れた」候補として書き出す。

使い方（手元のPCで実行する。データセンターからだとブロックされやすいため）:
    uv run python -m collector.galleries                      # 既定：各カテゴリ最大30ページ
    uv run python -m collector.galleries --max-pages 5        # お試し
    uv run python -m collector.galleries --only sankou,io3000 # 一部のギャラリーだけ

出力（--out、既定 collector/lists/galleries/）:
    excellent.csv     2か所以上に掲載。取り込み形式（import_listings）そのまま。計測の対象
    intermediate.csv  1か所だけに掲載。取り込み形式。MVPでは計測しない
    listings_raw.csv  集めた掲載情報すべて（確認用）

マナー:
    - 各ギャラリーの robots.txt に従う
    - 1リクエストごとに --delay 秒（既定3秒）待つ
    - 取得したHTMLは .cache/galleries/ に保存し、再実行では読み直さない（--refresh で取り直す）
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import re
import sys
import time
import urllib.robotparser
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from extractor.urls import is_top_page, match_key, normalize_url

USER_AGENT = (
    "web-design-ecosystem/0.1 (design research collector; "
    "+https://github.com/ryoga-miyaguni/web-design-ecosystem)"
)
CACHE_DIR = Path(".cache/galleries")
JAPANESE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
EVENT_WORDS = re.compile(r"イベント|フェス|祭|展覧会|展示会|EXPO|エキスポ|キャンペーン|周年|カンファレンス|サミット", re.I)
# ギャラリーやSNSなど、掲載サイトではないリンク
NOT_SITES = re.compile(
    r"(muuuuu\.org|s5-style\.com|io3000\.com|sankoudesign\.com|twitter\.com|x\.com|facebook\.com|"
    r"instagram\.com|youtube\.com|pinterest\.|line\.me|note\.com/|studio\.design/?$)",
    re.I,
)
CATEGORIES = ("lp_event", "lp_store", "lp_service", "corporate")


@dataclass
class Listing:
    gallery: str  # sources.name と同じ表記
    url: str  # 正規化済み
    title: str
    hint: str | None  # ギャラリー側の分類から推定したカテゴリ（無ければ None）
    japanese_flag: bool = False  # ギャラリーが「日本語サイト」と分類しているか
    listing_url: str = ""


# ---------------------------------------------------------------- 各ギャラリーのHTML解析
def _clean_title(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def parse_muuuuu(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("#category-archive-list li.c-post-list__item, li.c-post-list__item"):
        a = li.select_one("a.c-post-list__link")
        if not a or not a.get("href"):
            continue
        t = li.select_one(".c-post-list__ttl") or li.select_one("img")
        title = t.get_text(" ") if t and t.name != "img" else (t.get("alt") if t else "")
        out.append((a["href"], _clean_title(title)))
    return out


def parse_s5(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for a in soup.select('a[target="_blank"][href^="http"]'):
        img = a.find("img", alt=re.compile(r"のキャプチャ画像$"))
        if not img:
            continue
        title = re.sub(r"^「|」のキャプチャ画像$", "", img["alt"])
        out.append((a["href"], _clean_title(title)))
    return out


def parse_io3000(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("li.list-index__item"):
        a = li.select_one("a.list-index__target")
        if not a or not a.get("href"):
            continue
        t = li.select_one(".list-index__title")
        out.append((a["href"], _clean_title(t.get_text(" ") if t else "")))
    return out


def parse_sankou(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("li"):
        a = li.select_one(':scope > figure > a[target="_blank"]')
        if not a or not a.get("href"):
            continue
        img = a.find("img")
        out.append((a["href"], _clean_title(img.get("alt", "") if img else "")))
    return out


@dataclass
class Gallery:
    key: str
    name: str  # sources.name
    base: str
    parse: Callable[[str, str], list[tuple[str, str]]]
    # (一覧のパス, そのページの掲載に付けるカテゴリのヒント, 日本語サイトの一覧か)
    sections: list[tuple[str, str | None, bool]] = field(default_factory=list)
    page_path: Callable[[str, int], str] = lambda path, n: path if n == 1 else f"{path.rstrip('/')}/page/{n}/"
    # --max-pages に掛ける倍率。1ページの掲載数が少ないギャラリー（I/O 3000 は12件）で件数をそろえるため
    page_factor: int = 1


GALLERIES = {
    "muuuuu": Gallery(
        "muuuuu", "MUUUUU.ORG", "https://muuuuu.org", parse_muuuuu,
        [
            ("/category/sitetype/japanese-language-site", None, True),
            ("/category/sitetype/co", "corporate", False),
            ("/category/sitetype/service", "lp_service", False),
            ("/category/sitetype/brand", "lp_service", False),
            # 業種別の一覧から店舗系のヒントを取る（SANKOU! のカテゴリ別ページが403で読めないため）
            ("/category/industry/restaurant", "lp_store", False),
            ("/category/industry/food", "lp_store", False),
            ("/category/industry/beauty", "lp_store", False),
            ("/category/industry/trip", "lp_store", False),
            ("/category/industry/shopping", "lp_store", False),
        ],
    ),
    "s5": Gallery(
        "s5", "S5-Style", "https://www.s5-style.com", parse_s5,
        [
            ("/all/type/b2b-corporate/", "corporate", False),
            ("/all/type/landing-page/", "lp_service", False),
            ("/all/type/special-site/", "lp_service", False),
            ("/all/type/product/", "lp_service", False),
            ("/all/", None, False),
        ],
    ),
    "io3000": Gallery(
        "io3000", "I/O 3000", "https://io3000.com", parse_io3000,
        [("/", None, False)],
        page_factor=8,
    ),
    "sankou": Gallery(
        "sankou", "SANKOU!", "https://sankoudesign.com", parse_sankou,
        # カテゴリ別のページは自動取得に403を返すことがある（2026-12-20確認）。その場合は表示して飛ばし、
        # 全サイトの一覧（/category/web/）だけで掲載の有無を数える。拒否を回避する工夫はしない
        [
            ("/category/corporatesite/", "corporate", False),
            ("/category/lp/", "lp_service", False),
            ("/category/campaign-event-special/", "lp_event", False),
            ("/category/event-festival/", "lp_event", False),
            ("/category/cafe-restaurant-tavern/", "lp_store", False),
            ("/category/cooking-food-beverage/", "lp_store", False),
            ("/category/retail/", "lp_store", False),
            ("/category/hotel/", "lp_store", False),
            ("/category/salon/", "lp_store", False),
            ("/category/web/", None, False),
        ],
    ),
}


# ---------------------------------------------------------------- 取得（キャッシュ・robots・間隔）
class Fetcher:
    def __init__(self, delay: float, refresh: bool = False):
        self.delay = delay
        self.refresh = refresh
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.8"})
        self.robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._last = 0.0
        self.failed: list[tuple[str, int]] = []

    def _wait(self):
        dt = time.monotonic() - self._last
        if dt < self.delay:
            time.sleep(self.delay - dt)
        self._last = time.monotonic()

    def allowed(self, url: str) -> bool:
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
        rp = self.robots.get(origin)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                self._wait()
                r = self.session.get(origin + "/robots.txt", timeout=20)
                rp.parse(r.text.splitlines() if r.ok else [])
            except requests.RequestException:
                rp.parse([])
            self.robots[origin] = rp
        return rp.can_fetch(USER_AGENT, url)

    def get(self, url: str, first_page: bool = False) -> str | None:
        """HTMLを返す。404などで一覧の終わりに達したら None。"""
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache = CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".html")
        if cache.exists() and not self.refresh:
            text = cache.read_text(encoding="utf-8")
            if text or not first_page:
                return text or None
        if not self.allowed(url):
            print(f"  robots.txt で禁止されているため取得しません: {url}", file=sys.stderr)
            return None
        self._wait()
        try:
            r = self.session.get(url, timeout=30)
        except requests.RequestException as e:
            print(f"  取得できませんでした（{type(e).__name__}）: {url}", file=sys.stderr)
            self.failed.append((url, 0))
            return None
        if r.status_code == 200:
            cache.write_text(r.text, encoding="utf-8")
            return r.text
        if r.status_code == 404:  # 一覧の終わり。次回も読み直さない
            cache.write_text("", encoding="utf-8")
            return None
        # 403/429/5xx などは理由を表示し、キャッシュしない（次回の実行で取り直す）
        print(f"  取得できませんでした（HTTP {r.status_code}）: {url}", file=sys.stderr)
        self.failed.append((url, r.status_code))
        return None


def crawl(g: Gallery, fetcher: Fetcher, max_pages: int) -> Iterable[Listing]:
    for path, hint, japanese in g.sections:
        seen: set[str] = set()
        for n in range(1, max_pages * g.page_factor + 1):
            url = urljoin(g.base, g.page_path(path, n))
            html = fetcher.get(url, first_page=(n == 1))
            if not html:
                break
            items = g.parse(html, g.base)
            new = 0
            for href, title in items:
                if NOT_SITES.search(href) or not href.startswith("http"):
                    continue
                u = normalize_url(href)
                if u in seen:
                    continue
                seen.add(u)
                new += 1
                yield Listing(g.name, u, title, hint, japanese, url)
            print(f"  {g.name} {path} p{n}: {new}件", file=sys.stderr)
            if new == 0:  # 同じ一覧が返ってきた＝最終ページを越えた
                break


# ---------------------------------------------------------------- まとめ
def is_japanese(listings: list[Listing]) -> bool:
    if any(l.japanese_flag for l in listings):
        return True
    host = urlsplit(listings[0].url).netloc
    return host.endswith(".jp") or any(JAPANESE.search(l.title) for l in listings)


def decide_category(listings: list[Listing]) -> tuple[str, str]:
    """(カテゴリ, 根拠)。ギャラリー側の分類を優先し、無ければURLとタイトルから推定する。"""
    hints = {l.hint for l in listings if l.hint}
    titles = " ".join(l.title for l in listings)
    top = is_top_page(listings[0].url)
    if "lp_event" in hints:
        return "lp_event", "gallery"
    if EVENT_WORDS.search(titles) and not ("corporate" in hints and top):
        return "lp_event", "title"
    if "corporate" in hints and top:
        return "corporate", "gallery"
    if "lp_store" in hints:
        return "lp_store", "gallery"
    if hints & {"lp_service", "corporate"}:
        return ("corporate", "gallery") if top else ("lp_service", "gallery")
    return ("corporate", "url") if top else ("lp_service", "url")


def aggregate(listings: Iterable[Listing]) -> list[dict]:
    """同じサイトの掲載をまとめる。サイトごとに、出典の数・カテゴリ・掲載情報を返す。"""
    by_site: dict[str, list[Listing]] = defaultdict(list)
    for l in listings:
        by_site[match_key(l.url)].append(l)
    sites = []
    for key, ls in by_site.items():
        if not is_japanese(ls):
            continue
        category, basis = decide_category(ls)
        galleries = {}
        for l in ls:  # ギャラリーごとに1件（最初に見つかった掲載）
            galleries.setdefault(l.gallery, l)
        sites.append(
            {
                "key": key,
                "url": ls[0].url,
                "title": max((l.title for l in ls), key=len),
                "category": category,
                "category_basis": basis,
                "listings": list(galleries.values()),
            }
        )
    return sites


FIELDS = ["url", "category", "source_name", "title", "listed_on", "award_name", "listing_url", "search_query", "search_rank", "category_basis"]


def write_listing_csv(path: Path, sites: list[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for s in sorted(sites, key=lambda s: (s["category"], s["url"])):
            for l in s["listings"]:
                w.writerow(
                    {
                        "url": s["url"], "category": s["category"], "source_name": l.gallery,
                        "title": s["title"], "listed_on": "", "award_name": "",
                        "listing_url": l.listing_url, "search_query": "", "search_rank": "",
                        "category_basis": s["category_basis"],
                    }
                )
    return len(sites)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Webデザインギャラリーから掲載サイトを集める")
    ap.add_argument("--out", type=Path, default=Path("collector/lists/galleries"))
    ap.add_argument("--max-pages", type=int, default=30, help="カテゴリごとに読む最大ページ数")
    ap.add_argument("--delay", type=float, default=3.0, help="リクエストの間隔（秒）")
    ap.add_argument("--only", help="対象を絞る（例：sankou,io3000）。既定は4サイトすべて")
    ap.add_argument("--refresh", action="store_true", help="キャッシュを使わずに取り直す")
    args = ap.parse_args(argv)

    keys = [k.strip() for k in args.only.split(",")] if args.only else list(GALLERIES)
    fetcher = Fetcher(args.delay, args.refresh)
    listings: list[Listing] = []
    for k in keys:
        g = GALLERIES[k]
        print(f"{g.name} を収集中…", file=sys.stderr)
        listings += list(crawl(g, fetcher, args.max_pages))

    sites = aggregate(listings)
    excellent = [s for s in sites if len(s["listings"]) >= 2]
    intermediate = [s for s in sites if len(s["listings"]) == 1]
    write_listing_csv(args.out / "excellent.csv", excellent)
    write_listing_csv(args.out / "intermediate.csv", intermediate)
    with (args.out / "listings_raw.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["gallery", "url", "title", "hint", "japanese_flag", "listing_url"])
        for l in listings:
            w.writerow([l.gallery, l.url, l.title, l.hint or "", int(l.japanese_flag), l.listing_url])

    by_cat = defaultdict(int)
    for s in excellent:
        by_cat[s["category"]] += 1
    print(f"\n掲載 {len(listings)} 件 → 日本語サイト {len(sites)} 件")
    print(f"  優れた（2か所以上）: {len(excellent)} 件  {dict(by_cat)}")
    print(f"  中間（1か所のみ）  : {len(intermediate)} 件")
    print(f"出力: {args.out}/")
    if fetcher.failed:
        print(f"\n取得できなかったページ: {len(fetcher.failed)} 件（次回の実行で取り直します）")
        for url, status in fetcher.failed[:10]:
            print(f"  HTTP {status or '接続エラー'}: {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
