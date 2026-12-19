"""ギャラリー収集の解析とまとめ処理のテスト。HTMLは各ギャラリーの実際のカード（2026-12-20時点）から作った。"""

from pathlib import Path

from collector.galleries import Listing, aggregate, decide_category, parse_io3000, parse_muuuuu, parse_s5, parse_sankou
from extractor.urls import is_top_page, match_key, normalize_url, slug_for

F = Path(__file__).parent / "fixtures" / "galleries"


def read(name):
    return (F / name).read_text(encoding="utf-8")


def test_urls():
    assert normalize_url("https://WWW.Example.co.jp/lp/a/?utm_source=x#top") == "https://www.example.co.jp/lp/a/"
    assert normalize_url("example.jp") == "https://example.jp/"
    assert normalize_url("https://a.jp/index.html") == "https://a.jp/"
    assert match_key("http://www.a.jp/lp/") == match_key("https://a.jp/lp") == "a.jp/lp"
    assert match_key("https://a.jp/") != match_key("https://a.jp/lp/")
    assert is_top_page("https://a.jp/") and is_top_page("https://a.jp/ja/") and not is_top_page("https://a.jp/lp/")
    assert slug_for("https://a.jp/") == "a.jp"
    assert slug_for("https://a.jp/lp/x/") != slug_for("https://a.jp/lp/y/")


def test_parsers_on_real_markup():
    mu = parse_muuuuu(read("muuuuu.html"), "")
    assert mu[0] == ("https://nirnor.jp/", "nirnor inc.")
    assert mu[1][1].startswith("障がいのある方へ")
    s5 = parse_s5(read("s5.html"), "")
    assert ("https://www.hjsd.co.jp/", "株式会社北海道ジェイ・アール・システム開発｜JR北海道グループ") in s5
    assert all("x.com" not in u for u, _ in s5)  # キャプチャ画像の無いリンクは拾わない
    assert parse_io3000(read("io3000.html"), "") == [("https://www.jafco.co.jp/", "JAFCO")]
    sk = parse_sankou(read("sankou.html"), "")
    assert sk == [("https://www.eijudo.co.jp/lp/standard/", "開けて楽しい、食べておいしい。 | きびだんごの山方永寿堂")]


def L(gallery, url, title="", hint=None, jp=False):
    return Listing(gallery, normalize_url(url), title, hint, jp)


def test_categories():
    assert decide_category([L("SANKOU!", "https://a.jp/", hint="corporate")])[0] == "corporate"
    # コーポレートに分類されていても、トップページでなければLP扱い
    assert decide_category([L("S5-Style", "https://a.jp/service/", hint="corporate")])[0] == "lp_service"
    assert decide_category([L("SANKOU!", "https://a.jp/fes/", hint="lp_event")])[0] == "lp_event"
    assert decide_category([L("I/O 3000", "https://a.jp/2026/", title="沖縄タコスフェス2026")])[0] == "lp_event"
    assert decide_category([L("SANKOU!", "https://cafe.jp/", hint="lp_store")])[0] == "lp_store"
    assert decide_category([L("I/O 3000", "https://a.jp/")]) == ("corporate", "url")


def test_aggregate_counts_galleries_and_filters_japanese():
    ls = [
        L("MUUUUU.ORG", "https://www.nirnor.jp/", "nirnor inc.", jp=True),
        L("S5-Style", "http://nirnor.jp", "nirnor", hint="corporate"),
        L("S5-Style", "https://nirnor.jp/", "nirnor", hint=None),  # 同じギャラリーの重複は1件
        L("I/O 3000", "https://only-once.jp/", "一度だけ"),
        L("I/O 3000", "https://overseas.com/", "Overseas Inc."),  # 日本語サイトではないので除外
    ]
    sites = {s["key"]: s for s in aggregate(ls)}
    assert set(sites) == {"nirnor.jp", "only-once.jp"}
    assert len(sites["nirnor.jp"]["listings"]) == 2
    assert sites["nirnor.jp"]["category"] == "corporate"
    assert len(sites["only-once.jp"]["listings"]) == 1


def test_crawl_stops_at_end_and_skips_gallery_links():
    from collector.galleries import GALLERIES, crawl

    pages = {
        "https://io3000.com/": read("io3000.html"),
        "https://io3000.com/page/2/": read("io3000.html").replace("www.jafco.co.jp", "www.second.co.jp"),
        "https://io3000.com/page/3/": read("io3000.html").replace("www.jafco.co.jp", "www.second.co.jp"),  # 新しい掲載が無い＝終わり
    }

    class FakeFetcher:
        calls = []

        def get(self, url, first_page=False):
            self.calls.append(url)
            return pages.get(url)  # それ以外は404扱い

    f = FakeFetcher()
    got = list(crawl(GALLERIES["io3000"], f, max_pages=10))
    assert [g.url for g in got] == ["https://www.jafco.co.jp/", "https://www.second.co.jp/"]
    assert len(f.calls) == 3
    assert all(g.gallery == "I/O 3000" and g.listing_url.startswith("https://io3000.com/") for g in got)


def test_failed_pages_are_reported_and_not_cached(tmp_path, monkeypatch):
    """403 などで取れなかったページは理由を残し、キャッシュしない（SANKOU! が0件だった問題）。"""
    import collector.galleries as g

    monkeypatch.setattr(g, "CACHE_DIR", tmp_path)

    class Resp:
        def __init__(self, code, text=""):
            self.status_code, self.text, self.ok = code, text, code == 200

    f = g.Fetcher(delay=0)
    f.allowed = lambda url: True
    f.session.get = lambda url, timeout=0: Resp(403)
    assert f.get("https://sankoudesign.com/category/lp/", first_page=True) is None
    assert f.failed == [("https://sankoudesign.com/category/lp/", 403)]
    assert not list(tmp_path.iterdir())  # 失敗はキャッシュしない

    f.session.get = lambda url, timeout=0: Resp(200, "<ul></ul>")
    assert f.get("https://sankoudesign.com/category/lp/", first_page=True) == "<ul></ul>"  # 次の実行で取り直せる
