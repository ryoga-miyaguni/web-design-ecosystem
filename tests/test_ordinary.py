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


def test_index_retries_then_raises_and_caches_page_counts(monkeypatch):
    import collector.ordinary as o

    monkeypatch.setattr(o.time, "sleep", lambda s: None)

    class Resp:
        def __init__(self, code, payload=None):
            self.status_code, self._p = code, payload

        def json(self):
            return self._p

        def raise_for_status(self):
            pass

    class Session:
        def __init__(self, codes):
            self.codes, self.calls = list(codes), 0

        def get(self, url, params=None, timeout=0):
            self.calls += 1
            code = self.codes.pop(0) if self.codes else 200
            return Resp(code, {"pages": 7})

    s = Session([504, 503, 200])
    idx = o.Index(s, crawl="CC-MAIN-TEST", retries=4, backoff=0)
    assert idx.num_pages("*.jp", "regex-a") == 7
    assert idx.num_pages("*.jp", "regex-b") == 7  # 同じパターンは数え直さない
    assert s.calls == 3

    bad = o.Index(Session([504] * 10), crawl="CC-MAIN-TEST", retries=3, backoff=0)
    try:
        bad.num_pages("*.co.jp")
        raise AssertionError("例外が出るはず")
    except o.IndexUnavailable:
        pass
