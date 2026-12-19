"""普通のサイトの収集（Common Crawl）の判定とまとめ処理のテスト。ネットワークは使わない。"""

import random
import re

from collector.ordinary import POOLS, REJECT_HOST, Candidate, classify, collect, parse_quota


def test_pools_regex_select_expected_urls():
    corp = re.compile(POOLS["corporate"][1])
    assert corp.match("https://www.example.co.jp/") and not corp.match("https://www.example.co.jp/about/")
    lp = re.compile(POOLS["lp_service"][1])
    assert lp.match("https://a.jp/lp/summer/") and lp.match("https://a.jp/campaign/2026/") and lp.match("https://a.jp/products/lp01/")
    assert lp.match("https://a.jp/lp-spring/") and not lp.match("https://a.jp/") and not lp.match("https://a.jp/help/")
    store = re.compile(POOLS["lp_store"][1])
    assert store.match("https://cafe-mori.jp/") and not store.match("https://cafe-mori.jp/menu/")
    event = re.compile(POOLS["lp_event"][1])
    assert event.match("https://naha-fes.jp/") and event.match("https://a.jp/event/2026/")


def test_reject_hosts():
    for h in ["www.city.naha.okinawa.jp".replace("okinawa.jp", "lg.jp"), "u-ryukyu.ac.jp", "tabelog.jp", "ameblo.jp", "mext.go.jp"]:
        assert REJECT_HOST.search(h), h
    for h in ["example.co.jp", "online-shop.jp", "line-design.jp"]:
        assert not REJECT_HOST.search(h), h


def test_classify():
    assert classify(Candidate("https://a.co.jp/", "corporate"), "株式会社エー｜産業機械の製造") == "corporate"
    assert classify(Candidate("https://a.co.jp/", "corporate"), "カフェ・エー | 那覇市") == "lp_store"  # 店舗に回す
    assert classify(Candidate("https://a.co.jp/", "corporate"), "Example Inc.") is None  # 日本語でない
    assert classify(Candidate("https://a.co.jp/", "corporate"), "このドメインは売り出し中です") is None
    assert classify(Candidate("https://a.jp/lp/x/", "lp_service"), "新サービスのご案内") == "lp_service"
    assert classify(Candidate("https://cafe.jp/", "lp_store"), "株式会社エー物流") is None  # タイトルが店舗でない
    assert classify(Candidate("https://naha-fes.jp/", "lp_event"), "那覇フェス2026 公式サイト") == "lp_event"


def test_parse_quota():
    assert parse_quota("corporate=3,lp_event=1") == {"corporate": 3, "lp_event": 1}


def test_collect_meets_quota_and_skips_gallery_sites():
    class FakeIndex:
        crawl = "CC-MAIN-TEST"

        def num_pages(self, pattern, rx):
            return 2

        def page(self, pattern, rx, page):
            if rx == POOLS["corporate"][1]:
                return [f"https://co{page}{i}.co.jp/" for i in range(5)] + ["https://listed.co.jp/"]
            return []

    class FakeChecker:
        def title(self, url):
            return "株式会社テスト" if "co" in url else None

    gallery = ({"listed.co.jp"}, {"listed.co.jp"})
    rows = collect(FakeIndex(), FakeChecker(), {"corporate": 4}, random.Random(0), gallery, pages_per_round=2, max_rounds=3)
    assert len(rows) == 4
    assert all(r["category"] == "corporate" for r in rows)
    assert all("listed.co.jp" not in r["url"] for r in rows)  # ギャラリー掲載済みは除く


def test_build_mvp_picks_quota_and_prefers_gallery_basis(tmp_path):
    import csv

    from collector.build_mvp import main

    fields = ["url", "category", "source_name", "title", "category_basis"]
    ex = tmp_path / "excellent.csv"
    with ex.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i in range(5):  # ギャラリー分類のサイト5件（出典2つずつ）
            for src in ("MUUUUU.ORG", "S5-Style"):
                w.writerow({"url": f"https://g{i}.jp/", "category": "corporate", "source_name": src, "title": "t", "category_basis": "gallery"})
        for i in range(5):  # URLから推定したサイト5件
            for src in ("MUUUUU.ORG", "I/O 3000"):
                w.writerow({"url": f"https://u{i}.jp/", "category": "corporate", "source_name": src, "title": "t", "category_basis": "url"})
    od = tmp_path / "ordinary.csv"
    with od.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i in range(3):
            w.writerow({"url": f"https://o{i}.co.jp/", "category": "corporate", "source_name": "Common Crawl", "title": "t", "category_basis": "title"})
    out = tmp_path / "mvp.csv"
    assert main(["--excellent", str(ex), "--ordinary", str(od), "--out", str(out), "--quota", "corporate=4"]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    ex_urls = {r["url"] for r in rows if r["source_name"] != "Common Crawl"}
    assert len(ex_urls) == 4 and all(u.startswith("https://g") for u in ex_urls)  # ギャラリー分類を優先
    assert sum(r["source_name"] == "Common Crawl" for r in rows) == 3  # 普通のサイトは足りない分そのまま
    assert len([r for r in rows if r["url"] == next(iter(ex_urls))]) == 2  # 出典ごとの行は残る


def test_sampling_takes_few_per_page_to_avoid_alphabetical_clusters():
    from collector.ordinary import PER_PAGE, sample_candidates

    class FakeIndex:
        def num_pages(self, pattern, rx=""):
            return 50

        def page(self, pattern, rx, page):  # 1ページに似た名前のドメインが20件並ぶ
            return [f"https://crea{page:02d}{i:02d}.co.jp/" for i in range(20)]

    cands = sample_candidates(FakeIndex(), "corporate", random.Random(1), pages_to_try=10)
    assert len(cands) == 10 * PER_PAGE
    pages = {c.url[12:14] for c in cands}
    assert len(pages) == 10  # 10ページに散らばる


def test_index_outage_does_not_stop_collection(capsys):
    from collector.ordinary import IndexUnavailable

    class FlakyIndex:
        crawl = "CC-MAIN-TEST"

        def __init__(self):
            self.calls = 0

        def num_pages(self, pattern, rx=""):
            self.calls += 1
            if self.calls == 1:
                raise IndexUnavailable("HTTP 504")  # 最初の1回だけ落ちる
            return 3

        def page(self, pattern, rx, page):
            return [f"https://ok{page}{i}.co.jp/" for i in range(3)]

    class Checker:
        def title(self, url):
            return "株式会社テスト"

    rows = collect(FlakyIndex(), Checker(), {"corporate": 3}, random.Random(0), (set(), set()), pages_per_round=3, max_rounds=3)
    assert len(rows) == 3
    assert "再挑戦" in capsys.readouterr().err


def _fake_commoncrawl():
    """data.commoncrawl.org を模した偽のサーバー。cluster.idx と、gzip 圧縮した区画を返す。"""
    import gzip
    import json

    def block(lines):
        return gzip.compress(("\n".join(lines) + "\n").encode())

    def rec(surt, url, status="200", mime="text/html"):
        return f"{surt} 20261201000000 " + json.dumps({"url": url, "status": status, "mime": mime})

    b0 = block([rec("com,example)/", "https://example.com/")])
    b1 = block([
        rec("jp,co,alpha)/", "https://alpha.co.jp/"),
        rec("jp,co,alpha)/about", "https://alpha.co.jp/about/"),
        rec("jp,co,beta)/", "https://beta.co.jp/", status="404"),
        rec("jp,co,gamma)/", "https://gamma.co.jp/", mime="application/pdf"),
    ])
    b2 = block([rec("jp,naha-fes)/", "https://naha-fes.jp/")])
    data = b0 + b1 + b2
    cluster = "\n".join([
        f"com,example)/ 20261201000000\tcdx-00000.gz\t0\t{len(b0)}\t1",
        f"jp,co,alpha)/ 20261201000000\tcdx-00001.gz\t{len(b0)}\t{len(b1)}\t2",
        f"jp,naha-fes)/ 20261201000000\tcdx-00001.gz\t{len(b0) + len(b1)}\t{len(b2)}\t3",
    ])
    return cluster, data


class _Resp:
    def __init__(self, code, content=b"", text=""):
        self.status_code, self.content, self.text = code, content, text

    def iter_lines(self, decode_unicode=False):
        # 本物と同じく、文字コードの指定が無い配信ではバイト列が返る
        for line in self.text.splitlines():
            yield line.encode()


class _Session:
    def __init__(self, fail_first=0):
        self.cluster, self.data = _fake_commoncrawl()
        self.fail_first = fail_first
        self.calls = []

    def get(self, url, headers=None, timeout=0, stream=False):
        self.calls.append(url)
        if self.fail_first:
            self.fail_first -= 1
            return _Resp(503)
        if url.endswith("collections/index.html"):
            return _Resp(200, text="CC-MAIN-2026-47 CC-MAIN-2026-51 CC-MAIN-2026-49")
        if url.endswith("cluster.idx"):
            return _Resp(200, text=self.cluster)
        if "cdx-" in url:
            a, b = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            return _Resp(206, content=self.data[a : b + 1])
        return _Resp(404)


def test_index_reads_static_files(tmp_path, monkeypatch):
    import collector.ordinary as o

    monkeypatch.setattr(o.time, "sleep", lambda s: None)
    s = _Session(fail_first=2)  # 最初の2回は503（混雑）でも、再試行で通る
    idx = o.Index(s, retries=4, backoff=0, cache_dir=tmp_path)
    assert idx.crawl == "CC-MAIN-2026-51"  # 一覧の中で最新
    assert idx.num_pages("*.co.jp") == 1 and idx.num_pages("*.jp") == 2  # .com の区画は持たない
    # トップページ・200・HTML だけが残る
    assert idx.page("*.co.jp", o.POOLS["corporate"][1], 0) == ["https://alpha.co.jp/"]
    assert idx.page("*.jp", o.POOLS["lp_event"][1], 1) == ["https://naha-fes.jp/"]
    assert idx.page("*.jp", "", 99) == []  # 範囲外
    # 目次は手元に保存され、2回目以降はダウンロードしない
    n = sum(u.endswith("cluster.idx") for u in s.calls)
    o.Index(s, crawl="CC-MAIN-2026-51", cache_dir=tmp_path).num_pages("*.jp")
    assert sum(u.endswith("cluster.idx") for u in s.calls) == n == 1


def test_index_falls_back_and_raises_when_unreachable(tmp_path, monkeypatch):
    import collector.ordinary as o

    monkeypatch.setattr(o.time, "sleep", lambda s: None)
    idx = o.Index(_Session(fail_first=100), retries=2, backoff=0, cache_dir=tmp_path)
    assert idx.crawl == o.FALLBACK_CRAWL  # 最新が調べられなくても止まらない
    try:
        idx.num_pages("*.jp")
        raise AssertionError("例外が出るはず")
    except o.IndexUnavailable:
        pass


def test_rules_from_first_real_run():
    """2026-12-20 の試験実行で混じったものを除けるか。"""
    from collector.ordinary import registrable

    corp = re.compile(POOLS["corporate"][1])
    assert corp.match("https://www.create-sd.co.jp/") and corp.match("https://ashimori.co.jp/")
    for sub in ["https://store.create-sd.co.jp/", "https://newgrad.terrasky.co.jp/", "https://maison.kose.co.jp/"]:
        assert not corp.match(sub), sub
    assert registrable("store.create-sd.co.jp") == registrable("www.create-sd.co.jp") == "create-sd.co.jp"
    assert registrable("shop.epinard.jp") == "epinard.jp"

    # イベント：一覧・ブログ・カテゴリーのページや、「イベント」だけのタイトルは除く
    ev = lambda url, title: classify(Candidate(url, "lp_event"), title)
    assert ev("https://monobrain.jp/news/category/event", "イベント | お知らせ | THE NEXT COMPANY") is None
    assert ev("https://otani-kenso.co.jp/blog/blog_tax/event/", "イベント・キャンペーン｜現場ブログ") is None
    assert ev("https://www.harmonics.co.jp/category/event-producing/", "イベント制作に関する記事一覧") is None
    assert ev("https://info.snapmart.jp/reportevent/embed/", "テーブルフォトイベント2026") is None
    assert ev("https://naha-fes.jp/", "那覇フェス2026 公式サイト") == "lp_event"
    assert ev("https://a.jp/event/2026/", "秋のイベント2026｜ご案内") == "lp_event"

    # LP：ブログ記事やコラムは除く
    lp = lambda url: classify(Candidate(url, "lp_service"), "タイトル")
    assert lp("https://222progettie.jp/blog/lp-structure-inquiry/") is None
    assert lp("https://kiku-design.jp/lp/zero-to-one-branding/") == "lp_service"
