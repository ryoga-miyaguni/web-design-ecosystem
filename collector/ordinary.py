"""Common Crawl の URL 索引から「普通のサイト」を無作為に選ぶ。

使い方（手元のPCで実行する）:
    uv run python -m collector.ordinary                       # 既定の件数（カテゴリごとの目標は --quota）
    uv run python -m collector.ordinary --quota corporate=20,lp_service=10,lp_store=10,lp_event=5   # お試し

流れ:
    1. Common Crawl の最新クロールの索引から、候補のURLを無作為に取る
       （索引ファイルを data.commoncrawl.org から直接読む。初回だけ目次のダウンロードに数分かかる）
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
import gzip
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

SOURCE_NAME = "Common Crawl"

# 候補の取り方：カテゴリ → (索引に投げるURLパターン, URLの絞り込み正規表現)
POOLS = {
    # サブドメイン（store. / newgrad. / maison. など）は会社のトップページではないので除く
    "corporate": ("*.co.jp", r"^https?://(?:www\.)?[^./]+\.co\.jp/$"),
    "lp_service": ("*.jp", r"^https?://[^/]+/(?:[^?#]*/)?(?:lp|campaign|cp|special|feature)(?:[0-9_-][^/?#]*)?/"),
    # 店舗・イベントは無作為な .jp だと出現率が低すぎるので、URLの語で候補を絞り、タイトルで確かめる
    "lp_store": (
        "*.jp",
        r"^https?://[^/]*(cafe|coffee|bakery|bread|patisserie|sweets|ramen|sushi|soba|udon|yakiniku|izakaya|bistro|"
        r"dining|restaurant|hotel|ryokan|inn|hostel|salon|hair|nail|esthe|beauty|flower|shop|store)[^/]*/$",
    ),
    "lp_event": ("*.jp", r"^https?://[^?#]*(fes|festival|event|matsuri|expo|summit|conference)"),
}
# 記事の一覧・ブログ・カテゴリーなど、LPやイベントのページではないもの
LISTING_PATH = re.compile(r"/(category|categories|tag|tags|archives?|news|blog|blogs|column|columns|topics|info|information|page)/|/embed/?$", re.I)
# イベントのタイトル：「イベント」だけでは一覧ページも拾うので、具体的な催しを表す語か年号を求める
EVENT_TITLE = re.compile(r"フェス|フェスティバル|祭り|まつり|祭|展覧会|展示会|博覧会|EXPO|エキスポ|カンファレンス|サミット|フォーラム|マルシェ|花火|コンサート|ライブ|20[0-9]{2}", re.I)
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


SECOND_LEVEL = {"co", "or", "ne", "ac", "go", "ed", "lg", "gr", "ad"}


def registrable(host: str) -> str:
    """登録ドメイン。store.create-sd.co.jp → create-sd.co.jp、shop.epinard.jp → epinard.jp"""
    labels = host.lower().removeprefix("www.").split(".")
    n = 3 if len(labels) >= 3 and labels[-1] == "jp" and labels[-2] in SECOND_LEVEL else 2
    return ".".join(labels[-n:])


@dataclass
class Candidate:
    url: str
    pool: str


# ---------------------------------------------------------------- Common Crawl の索引
# 検索用サーバー（index.commoncrawl.org）は混雑で504や切断が多いため使わない。
# 同じ索引が静的ファイルとして data.commoncrawl.org で公開されているので、それを直接読む。
#   cluster.idx : 索引の目次。約3,000件ごとの区画の「先頭のキー・ファイル名・位置・長さ」が並ぶ
#   cdx-NNNNN.gz: 区画ごとに gzip で圧縮された索引本体。目次の位置と長さで、その区画だけを取得できる
# キーは SURT 形式（example.co.jp → "jp,co,example)/"）なので、.jp の区画は "jp," で始まる。
DATA_SERVER = "https://data.commoncrawl.org"
FALLBACK_CRAWL = "CC-MAIN-2026-51"  # 最新のクロールが調べられないときに使う
INDEX_CACHE = Path(".cache/commoncrawl")


class IndexUnavailable(RuntimeError):
    """Common Crawl のファイルを取得できなかった。"""


def surt_prefix(pattern: str) -> str:
    """'*.co.jp' → 'jp,co,'、'*.jp' → 'jp,'"""
    labels = pattern.removeprefix("*.").split(".")
    return ",".join(reversed(labels)) + ","


class Index:
    def __init__(self, session: requests.Session, crawl: str | None = None, retries: int = 6, backoff: float = 15.0, cache_dir: Path = INDEX_CACHE):
        self.s = session
        self.retries = retries
        self.backoff = backoff
        self.cache_dir = cache_dir
        self._blocks: list[tuple[str, str, int, int]] | None = None  # (先頭キー, ファイル名, 位置, 長さ)
        self.crawl = crawl or self.latest_crawl()

    # -- 取得（再試行つき）
    def _get(self, url: str, headers: dict | None = None, stream: bool = False) -> requests.Response:
        last = "応答なし"
        for i in range(self.retries):
            try:
                r = self.s.get(url, headers=headers or {}, timeout=180, stream=stream)
            except requests.RequestException as e:
                last = type(e).__name__
            else:
                if r.status_code in (200, 206):
                    return r
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise IndexUnavailable(f"HTTP {r.status_code}: {url}")
                last = f"HTTP {r.status_code}"
            wait = self.backoff * (i + 1)
            print(f"  Common Crawl に接続できません（{last}）。{wait:.0f}秒待って再試行します", file=sys.stderr)
            time.sleep(wait)
        raise IndexUnavailable(last)

    def latest_crawl(self) -> str:
        try:
            r = self._get(f"{DATA_SERVER}/cc-index/collections/index.html")
            ids = sorted(set(re.findall(r"CC-MAIN-\d{4}-\d{2}", r.text)))
            if ids:
                return ids[-1]
        except IndexUnavailable:
            pass
        print(f"  最新のクロールを調べられなかったので {FALLBACK_CRAWL} を使います", file=sys.stderr)
        return FALLBACK_CRAWL

    # -- 目次（.jp の区画だけを手元に残す）
    def blocks(self) -> list[tuple[str, str, int, int]]:
        if self._blocks is not None:
            return self._blocks
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache = self.cache_dir / f"{self.crawl}-jp-blocks.tsv"
        if not cache.exists():
            print(f"  索引の目次（cluster.idx）を取得しています。初回だけ数分かかります", file=sys.stderr)
            r = self._get(f"{DATA_SERVER}/cc-index/collections/{self.crawl}/indexes/cluster.idx", stream=True)
            tmp = cache.with_suffix(".part")
            with tmp.open("w", encoding="utf-8") as f:
                # cluster.idx は文字コードの指定なしで配信されるため、行はバイト列で届く。自分でデコードする
                for raw in r.iter_lines():
                    line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
                    if line.startswith("jp,"):
                        f.write(line + "\n")
            tmp.rename(cache)
        out = []
        for line in cache.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 4:
                key = parts[0].split(" ")[0]
                out.append((key, parts[1], int(parts[2]), int(parts[3])))
        self._blocks = out
        return out

    def _matching(self, pattern: str) -> list[tuple[str, str, int, int]]:
        prefix = surt_prefix(pattern)
        return [b for b in self.blocks() if b[0].startswith(prefix)]

    def num_pages(self, pattern: str, url_regex: str = "") -> int:
        return len(self._matching(pattern))

    def page(self, pattern: str, url_regex: str, page: int) -> list[str]:
        """区画を1つ取得し、条件（200・HTML・URLの正規表現）に合うURLを返す。"""
        blocks = self._matching(pattern)
        if not 0 <= page < len(blocks):
            return []
        _, name, offset, length = blocks[page]
        r = self._get(
            f"{DATA_SERVER}/cc-index/collections/{self.crawl}/indexes/{name}",
            headers={"Range": f"bytes={offset}-{offset + length - 1}"},
        )
        try:
            text = gzip.decompress(r.content).decode("utf-8", "replace")
        except OSError:
            return []
        rx = re.compile(url_regex) if url_regex else None
        urls = []
        for line in text.splitlines():
            parts = line.split(" ", 2)
            if len(parts) < 3:
                continue
            try:
                rec = json.loads(parts[2])
            except ValueError:
                continue
            url = rec.get("url", "")
            if str(rec.get("status")) != "200" or "html" not in rec.get("mime", ""):
                continue
            if rx and not rx.match(url):
                continue
            urls.append(url)
        return urls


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
            if registrable(host) in hosts or REJECT_HOST.search(host):
                continue
            hosts.add(registrable(host))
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
        if LISTING_PATH.search(urlsplit(c.url).path):
            return None
        return "lp_event" if EVENT_WORDS.search(title) and EVENT_TITLE.search(title) else None
    if c.pool == "lp_store":
        return "lp_store" if STORE_WORDS.search(title) else None
    if c.pool == "lp_service":
        if is_top_page(c.url) or LISTING_PATH.search(urlsplit(c.url).path):
            return None
        return "lp_service"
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
                hosts.add(registrable(urlsplit(row["url"]).netloc))
    return keys, hosts


def parse_quota(s: str) -> dict[str, int]:
    out = {}
    for part in s.split(","):
        k, v = part.split("=")
        out[k.strip()] = int(v)
    return out


def collect(index: Index, checker: PageChecker, quota: dict[str, int], rng: random.Random, gallery: tuple[set, set], pages_per_round: int = 10, max_rounds: int = 120, out: list[dict] | None = None) -> list[dict]:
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
                domain = registrable(urlsplit(c.url).netloc)
                if domain in seen_hosts or domain in ghosts or match_key(c.url) in keys:
                    continue
                seen_hosts.add(domain)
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
    print(f"Common Crawl {index.crawl} の索引を使います（data.commoncrawl.org から直接読む）", file=sys.stderr)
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
