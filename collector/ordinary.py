"""Common Crawl の URL 索引から「普通のサイト」を無作為に選ぶ。

使い方（手元のPCで実行する）:
    uv run python -m collector.ordinary                       # 既定の件数（カテゴリごとの目標は --quota）
    uv run python -m collector.ordinary --quota corporate=20,lp_service=10,lp_store=10,lp_event=5   # お試し

流れ:
    1. Common Crawl の最新クロールの索引から、候補のURLを無作為に取る
         - corporate  : *.co.jp のトップページ
         - lp_service : *.jp のうち、パスに /lp/ /campaign/ などを含むページ
         - lp_store   : *.jp のトップページのうち、ホスト名に cafe / hotel / salon などを含むもの
         - lp_event   : *.jp のうち、URLに fes / event / matsuri などを含むページ
           （どちらも無作為だと出現率が低すぎるため、URLの語で候補を絞る。最終判断はタイトルで行う）
    2. 候補ページを1回だけ取得し、タイトルを読む（robots.txt に従う。1サイト1リクエスト）
    3. 日本語でない、売り物のドメイン、ポータル・SNS、ギャラリー掲載済みのサイトを除き、
       タイトルとURLからカテゴリを決める
    4. 目標数に達したら終了。collector/lists/ordinary/ordinary.csv に取り込み形式で書き出す

無作為に選ぶ理由：検索の上位はSEOに力を入れたサイトやポータルに偏る。索引から無作為に選ぶほうが、
「世の中の普通のサイト」に近い見本になり、同じ乱数の種で何度でも選び直せる。
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
import time
import urllib.robotparser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from collector.galleries import EVENT_WORDS, JAPANESE, USER_AGENT
from extractor.urls import is_top_page, match_key, normalize_url

INDEX_SERVER = "https://index.commoncrawl.org"
SOURCE_NAME = "Common Crawl"

# 候補の取り方：カテゴリ → (索引に投げるURLパターン, URLの絞り込み正規表現)
POOLS = {
    "corporate": ("*.co.jp", r"^https?://[^/]+/$"),
    "lp_service": ("*.jp", r"^https?://[^/]+/(?:[^?#]*/)?(?:lp|campaign|cp|special|feature)(?:[0-9_-][^/?#]*)?/"),
    # 店舗・イベントは無作為な .jp だと出現率が低すぎるので、URLの語で候補を絞り、タイトルで確かめる
    "lp_store": (
        "*.jp",
        r"^https?://[^/]*(cafe|coffee|bakery|bread|patisserie|sweets|ramen|sushi|soba|udon|yakiniku|izakaya|bistro|"
        r"dining|restaurant|hotel|ryokan|inn|hostel|salon|hair|nail|esthe|beauty|flower|shop|store)[^/]*/$",
    ),
    "lp_event": ("*.jp", r"^https?://[^?#]*(fes|festival|event|matsuri|expo|summit|conference)"),
}
STORE_WORDS = re.compile(
    r"カフェ|喫茶|レストラン|食堂|居酒屋|酒場|ビストロ|ラーメン|そば|うどん|寿司|焼肉|焼き鳥|ベーカリー|パン屋|ケーキ|洋菓子|和菓子|"
    r"ホテル|旅館|民宿|ゲストハウス|宿|美容室|ヘアサロン|美容院|理容|サロン|ネイル|エステ|まつげ|花屋|フラワー|雑貨|古着|セレクトショップ",
)
# 普通のサイトとして使えないもの
REJECT_TITLE = re.compile(
    r"ドメイン|domain|for sale|売り出し中|準備中|工事中|coming soon|ログイン|login|404|not found|forbidden|"
    r"しばらくお待ちください|just a moment|access denied|アクセスが拒否",
    re.I,
)
REJECT_HOST = re.compile(
    r"(^|\.)(google|yahoo|rakuten|amazon|facebook|twitter|x|instagram|youtube|line|note|ameblo|hatena|livedoor|fc2|"
    r"wix|jimdo|peraichi|studio|tabelog|hotpepper|gnavi|retty|jalan|ikyu|rurubu|wikipedia|go|lg|ac|ed|ne)\.(co\.)?jp$|"
    r"(^|\.)(go|lg|ac|ed|gr)\.jp$",
    re.I,
)


@dataclass
class Candidate:
    url: str
    pool: str


# ---------------------------------------------------------------- Common Crawl の索引
class IndexUnavailable(RuntimeError):
    """索引サーバーが混雑などで応答しなかった。"""


class Index:
    def __init__(self, session: requests.Session, crawl: str | None = None, retries: int = 6, backoff: float = 15.0):
        self.s = session
        self.retries = retries
        self.backoff = backoff
        self._pages: dict[str, int] = {}
        self.crawl = crawl or self.latest_crawl()

    def _get(self, url: str, params: dict) -> requests.Response:
        last = "応答なし"
        for i in range(self.retries):
            try:
                r = self.s.get(url, params=params, timeout=180)
            except requests.RequestException as e:
                last = type(e).__name__
            else:
                if r.status_code not in (429, 500, 502, 503, 504):
                    return r
                last = f"HTTP {r.status_code}"
            # 索引サーバーは混みやすいので、間隔を広げながら待って再試行する
            wait = self.backoff * (i + 1)
            print(f"  索引サーバーが混雑しています（{last}）。{wait:.0f}秒待って再試行します", file=sys.stderr)
            time.sleep(wait)
        raise IndexUnavailable(last)

    def latest_crawl(self) -> str:
        r = self.s.get(f"{INDEX_SERVER}/collinfo.json", timeout=60)
        r.raise_for_status()
        return r.json()[0]["id"]  # 先頭が最新

    def num_pages(self, pattern: str, url_regex: str = "") -> int:
        if pattern not in self._pages:
            r = self._get(f"{INDEX_SERVER}/{self.crawl}-index", {"url": pattern, "showNumPages": "true", "output": "json"})
            r.raise_for_status()
            self._pages[pattern] = int(r.json()["pages"])
        return self._pages[pattern]

    def page(self, pattern: str, url_regex: str, page: int) -> list[str]:
        r = self._get(f"{INDEX_SERVER}/{self.crawl}-index", self._params(pattern, url_regex, page=str(page)))
        if r.status_code in (400, 404):  # 範囲外のページ、または条件に合う行が無いページ
            return []
        r.raise_for_status()
        urls = []
        for line in r.text.splitlines():
            try:
                urls.append(json.loads(line)["url"])
            except (ValueError, KeyError):
                continue
        return urls

    @staticmethod
    def _params(pattern: str, url_regex: str, **extra) -> dict:
        return {
            "url": pattern,
            "output": "json",
            "fl": "url",
            "filter": ["status:200", "mime:text/html", f"~url:{url_regex}"],
            **extra,
        }


PER_PAGE = 3  # 索引はドメイン名の順に並ぶため、1ページから多く取ると似た名前のサイトに偏る


def sample_candidates(index: Index, pool: str, rng: random.Random, pages_to_try: int) -> list[Candidate]:
    """索引の無作為なページから候補を取る。1ページから最大 PER_PAGE 件、同じホストは1件にまとめる。"""
    pattern, rx = POOLS[pool]
    total = index.num_pages(pattern, rx)
    out, hosts = [], set()
    for p in rng.sample(range(total), min(pages_to_try, total)):
        urls = index.page(pattern, rx, p)
        rng.shuffle(urls)
        taken = 0
        for u in urls:
            if taken >= PER_PAGE:
                break
            u = normalize_url(u)
            host = urlsplit(u).netloc.removeprefix("www.")
            if host in hosts or REJECT_HOST.search(host):
                continue
            hosts.add(host)
            out.append(Candidate(u, pool))
            taken += 1
    return out


# ---------------------------------------------------------------- 候補ページの確認
class PageChecker:
    def __init__(self, session: requests.Session, delay: float):
        self.s = session
        self.delay = delay
        self._last = 0.0

    def _wait(self):
        dt = time.monotonic() - self._last
        if dt < self.delay:
            time.sleep(self.delay - dt)
        self._last = time.monotonic()

    def allowed(self, url: str) -> bool:
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
        rp = urllib.robotparser.RobotFileParser()
        try:
            self._wait()
            r = self.s.get(origin + "/robots.txt", timeout=15)
            rp.parse(r.text.splitlines() if r.ok else [])
        except requests.RequestException:
            rp.parse([])
        return rp.can_fetch(USER_AGENT, url)

    def title(self, url: str) -> str | None:
        """ページのタイトル。取れない・リダイレクトで別サイトに飛ぶ場合は None。"""
        if not self.allowed(url):
            return None
        self._wait()
        try:
            r = self.s.get(url, timeout=20, stream=True)
            if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
                return None
            if urlsplit(r.url).netloc.removeprefix("www.") != urlsplit(url).netloc.removeprefix("www."):
                return None  # 別のドメインへ転送された（ドメイン売買・閉鎖など）
            body = r.raw.read(300_000, decode_content=True)
        except (requests.RequestException, OSError):
            return None
        soup = BeautifulSoup(body, "html.parser")
        t = soup.title.get_text(" ", strip=True) if soup.title else ""
        return re.sub(r"\s+", " ", t)[:200]


def classify(c: Candidate, title: str) -> str | None:
    """候補をカテゴリに振り分ける。使えない候補は None。"""
    if not title or not JAPANESE.search(title) or REJECT_TITLE.search(title):
        return None
    if c.pool == "lp_event":
        return "lp_event" if EVENT_WORDS.search(title) else None
    if c.pool == "lp_store":
        return "lp_store" if STORE_WORDS.search(title) else None
    if c.pool == "lp_service":
        return "lp_service" if not is_top_page(c.url) else None
    if c.pool == "corporate":
        # 店舗やイベントのサイトは、それぞれのカテゴリに回す
        if EVENT_WORDS.search(title):
            return "lp_event"
        if STORE_WORDS.search(title):
            return "lp_store"
        return "corporate"
    return None


def load_gallery_keys(path: Path) -> tuple[set[str], set[str]]:
    """ギャラリーに載ったサイト（中間を含む）のキーとホスト。普通のサイトから除くため。"""
    keys, hosts = set(), set()
    if path.exists():
        with path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                keys.add(match_key(row["url"]))
                hosts.add(urlsplit(row["url"]).netloc.removeprefix("www."))
    return keys, hosts


def parse_quota(s: str) -> dict[str, int]:
    out = {}
    for part in s.split(","):
        k, v = part.split("=")
        out[k.strip()] = int(v)
    return out


def collect(index: Index, checker: PageChecker, quota: dict[str, int], rng: random.Random, gallery: tuple[set, set], pages_per_round: int = 10, max_rounds: int = 40, out: list[dict] | None = None) -> list[dict]:
    got: dict[str, list[dict]] = {k: [] for k in quota}
    out = out if out is not None else []
    seen_hosts: set[str] = set()
    keys, ghosts = gallery
    for round_ in range(max_rounds):
        need = [k for k in quota if len(got[k]) < quota[k]]
        if not need:
            break
        # 店舗・イベントは全体の .jp から引き当てるので、必要なカテゴリの候補を順に取る
        for pool in need:
            try:
                candidates = sample_candidates(index, pool, rng, pages_per_round)
            except (IndexUnavailable, requests.RequestException) as e:
                print(f"  {pool}: 索引サーバーから候補を取れませんでした（{e}）。次のラウンドで再挑戦します", file=sys.stderr)
                continue
            for c in candidates:
                host = urlsplit(c.url).netloc.removeprefix("www.")
                if host in seen_hosts or host in ghosts or match_key(c.url) in keys:
                    continue
                seen_hosts.add(host)
                title = checker.title(c.url)
                cat = classify(c, title or "")
                if cat and cat in got and len(got[cat]) < quota[cat]:
                    row = {"url": c.url, "category": cat, "title": title}
                    got[cat].append(row)
                    out.append(row)  # 途中で止めても残るよう、呼び出し元のリストにも入れる
                    print(f"  [{cat}] {len(got[cat])}/{quota[cat]} {c.url}  {title[:40]}", file=sys.stderr)
                if len(got[pool]) >= quota[pool]:
                    break
        print(f"ラウンド{round_ + 1}: " + ", ".join(f"{k} {len(v)}/{quota[k]}" for k, v in got.items()), file=sys.stderr)
    return out


FIELDS = ["url", "category", "source_name", "title", "listed_on", "award_name", "listing_url", "search_query", "search_rank", "category_basis"]


def write_csv(path: Path, rows: list[dict], crawl: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({**{k: "" for k in FIELDS}, "url": r["url"], "category": r["category"], "source_name": SOURCE_NAME,
                        "title": r["title"], "search_query": crawl, "category_basis": "title"})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Common Crawl から普通のサイトを無作為に選ぶ")
    ap.add_argument("--out", type=Path, default=Path("collector/lists/ordinary/ordinary.csv"))
    ap.add_argument("--quota", default="corporate=100,lp_service=40,lp_store=50,lp_event=10", help="カテゴリごとの目標数")
    ap.add_argument("--galleries", type=Path, default=Path("collector/lists/galleries/listings_raw.csv"), help="除外するギャラリー掲載サイト")
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--delay", type=float, default=1.0, help="候補ページを確認する間隔（秒）。相手はすべて別のサイト")
    ap.add_argument("--crawl", help="Common Crawl のクロールID（既定は最新）")
    args = ap.parse_args(argv)

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.8"})
    index = Index(session, args.crawl)
    print(f"Common Crawl {index.crawl} の索引を使います", file=sys.stderr)
    quota = parse_quota(args.quota)
    rows: list[dict] = []
    try:
        rows = collect(index, PageChecker(session, args.delay), quota, random.Random(args.seed), load_gallery_keys(args.galleries), out=rows)
    except KeyboardInterrupt:
        print("\n中断しました。ここまでに集まった分を保存します", file=sys.stderr)
    write_csv(args.out, rows, index.crawl)
    counts = {k: sum(r["category"] == k for r in rows) for k in quota}
    print(f"\n普通のサイト {len(rows)} 件 {counts}\n出力: {args.out}")
    short = {k: quota[k] - counts[k] for k in quota if counts[k] < quota[k]}
    if short:
        print(f"目標に届かなかったカテゴリ: {short}（--quota を下げるか、もう一度実行してください）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
