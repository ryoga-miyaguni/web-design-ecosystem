"""テスト用の2ページを計測し、整ったページと雑然としたページで特徴量が期待どおりの向きに出るかを確かめる。

ネットワークを使わず file:// で開く。Chrome の場所は CHROME_PATH で指定できる。
"""

import json
from pathlib import Path

import pytest

from extractor.measure import main

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    urls = [(FIXTURES / name).resolve().as_uri() for name in ("tidy.html", "cluttered.html")]
    args = ["--allow-local", "--out", str(out), "--delay", "0"]
    for u in urls:
        args += ["--url", u]
    assert main(args) == 0
    data = {}
    for p in (out / "json").glob("*.json"):
        r = json.loads(p.read_text(encoding="utf-8"))
        data[(Path(r["url"]).stem, r["viewport"])] = r["features"]
    return data


def test_all_features_present(results):
    expected = {
        "body_font_size_px", "body_line_height_ratio", "body_letter_spacing_em", "heading_to_body_ratio",
        "font_size_levels", "font_family_count", "body_chars_per_line",
        "color_count_95", "bg_lightness", "mean_saturation", "accent_area_ratio", "body_contrast_ratio",
        "fv_whitespace_ratio", "content_max_width_px", "section_count", "section_space_mean_px",
        "section_space_std_px", "center_align_ratio", "image_area_ratio",
        "radius_distinct_count", "radius_mode_px", "motion_element_count",
    }
    for key, feats in results.items():
        missing = expected - feats.keys()
        assert not missing, f"{key}: {missing}"


def test_typography(results):
    tidy, messy = results[("tidy", "desktop")], results[("cluttered", "desktop")]
    assert tidy["body_font_size_px"] == 16
    assert tidy["body_line_height_ratio"] == pytest.approx(1.8, abs=0.01)
    assert tidy["body_letter_spacing_em"] == pytest.approx(0.04, abs=0.005)
    assert tidy["heading_to_body_ratio"] == pytest.approx(3.0, abs=0.01)
    assert messy["font_family_count"] > tidy["font_family_count"]
    assert messy["font_size_levels"] > tidy["font_size_levels"]
    # 本文の幅 720-48=672px ÷ 16px ≒ 42字
    assert 38 <= tidy["body_chars_per_line"] <= 44


def test_color_and_contrast(results):
    tidy, messy = results[("tidy", "desktop")], results[("cluttered", "desktop")]
    assert tidy["body_contrast_ratio"] > messy["body_contrast_ratio"]
    assert tidy["accent_area_ratio"] < messy["accent_area_ratio"]
    assert tidy["mean_saturation"] < messy["mean_saturation"]
    assert tidy["bg_lightness"] > 0.9


def test_layout_and_decoration(results):
    tidy, messy = results[("tidy", "desktop")], results[("cluttered", "desktop")]
    assert tidy["section_count"] == 3
    assert tidy["section_space_mean_px"] >= 100
    assert tidy["content_max_width_px"] <= 680
    assert messy["center_align_ratio"] > tidy["center_align_ratio"]
    assert messy["radius_distinct_count"] > tidy["radius_distinct_count"]
    assert tidy["radius_mode_px"] == 8
    assert messy["motion_element_count"] >= 1
    assert tidy["fv_whitespace_ratio"] > messy["fv_whitespace_ratio"]


def test_mobile_viewport(results):
    tidy_m = results[("tidy", "mobile")]
    assert tidy_m["_meta"]["viewport_width"] == 390
    assert tidy_m["content_max_width_px"] <= 390


def test_split_text_and_vertical_titles(tmp_path):
    """1文字ずつ span で包んだ段落と、大量の短い縦書き見出しがあっても、本文を正しく拾う（nob-sakuma.com で見つかった問題）。"""
    url = (FIXTURES / "split_vertical.html").resolve().as_uri()
    assert main(["--allow-local", "--out", str(tmp_path), "--delay", "0", "--viewports", "desktop", "--url", url]) == 0
    f = json.loads((tmp_path / "json" / "split-vertical_desktop.json").read_text(encoding="utf-8"))["features"]
    assert f["body_font_size_px"] == 16  # 見出しの22pxではなく本文の16px
    assert f["body_line_height_ratio"] == pytest.approx(1.8, abs=0.01)
    assert 36 <= f["body_chars_per_line"] <= 42  # 640px ÷ 16px = 40字（1文字ではない）
    assert f["motion_element_count"] == 0  # transition だけなので、キーフレームの動きは無し
    assert 0 < f["transition_element_ratio"] < 0.1  # 70文字分の span はブロック1つとして数える
    assert f["radius_mode_px"] == 8  # 6pxの点は数えない


def test_bot_challenge_page_is_an_error(tmp_path, monkeypatch):
    """ボット確認ページは計測せず、エラーとして記録する（www.issoh.co.jp で見つかった問題）。"""
    import extractor.measure as m

    monkeypatch.setattr(m, "CHALLENGE_WAIT_MS", 200)
    url = (FIXTURES / "challenge.html").resolve().as_uri()
    assert main(["--allow-local", "--out", str(tmp_path), "--delay", "0", "--viewports", "desktop", "--url", url]) == 1
    r = json.loads((tmp_path / "json" / "challenge_desktop.json").read_text(encoding="utf-8"))
    assert r["status"] == "error" and r["features"] is None
    assert "ボット確認ページ" in r["error"]


def test_shard_splits_urls_evenly(tmp_path, monkeypatch):
    """--shard k/N で、URLが重複も漏れもなく N 等分される。"""
    import extractor.measure as m

    csv_path = tmp_path / "list.csv"
    csv_path.write_text("url\n" + "\n".join(f"https://s{i}.jp/" for i in range(10)) + "\n", encoding="utf-8")
    seen = []
    monkeypatch.setattr(m, "measure_one", lambda browser, url, vp, out: (seen.append(url), m.Result(url, vp, "ok", {}, None, None, "t"))[1])

    class FakeBrowser:
        def close(self):
            pass

    class FakePW:
        def __enter__(self):
            return type("P", (), {"chromium": type("C", (), {"launch": staticmethod(lambda **kw: FakeBrowser())})})()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(m, "sync_playwright", lambda: FakePW())
    for k in range(3):
        assert m.main(["--csv", str(csv_path), "--viewports", "desktop", "--delay", "0", "--out", str(tmp_path / "o"), "--shard", f"{k}/3"]) == 0
    assert sorted(seen) == sorted(f"https://s{i}.jp/" for i in range(10))


def test_uploader_retries_and_keeps_numbers_when_screenshot_fails(tmp_path):
    """スクリーンショットの保存が520などで失敗し続けても、数値は保存して止まらない（担当分6が落ちた問題）。"""
    from extractor.upload import Uploader

    shot = tmp_path / "s.png"
    shot.write_bytes(b"png")
    inserted, attempts = [], {"upload": 0}

    class Bucket:
        def upload(self, path, data, file_options=None, **kw):
            attempts["upload"] += 1
            raise RuntimeError("StorageApiError 520")

    class Query:
        def __init__(self, table):
            self.table = table

        def select(self, *a):
            return self

        def eq(self, *a):
            return self

        def limit(self, *a):
            return self

        def insert(self, row):
            inserted.append(row)
            return self

        def execute(self):
            return type("R", (), {"data": [{"id": 7}]})()

    class DB:
        storage = type("S", (), {"from_": staticmethod(lambda b: Bucket())})()

        def table(self, name):
            return Query(name)

    up = Uploader(DB(), sleep=lambda s: None)
    up.save_measurement({"url": "https://a.jp/", "viewport": "desktop", "status": "ok", "extractor_version": "0.2.1",
                         "features": {"x": 1}, "screenshot": str(shot), "measured_at": "2026-12-20T00:00:00+00:00"})
    assert attempts["upload"] == 3  # 3回試した
    assert inserted and inserted[0]["screenshot_path"] is None and inserted[0]["features"] == {"x": 1}


def test_inner_scroll_page_is_unrolled_and_era_hints(tmp_path):
    """内側の箱がスクロールする作りでも、ページ全体を測れる（MVPで56件が1画面分しか測れなかった問題）。"""
    url = (FIXTURES / "inner_scroll.html").resolve().as_uri()
    assert main(["--allow-local", "--out", str(tmp_path), "--delay", "0", "--viewports", "desktop", "--url", url]) == 0
    f = json.loads((tmp_path / "json" / "inner-scroll_desktop.json").read_text(encoding="utf-8"))["features"]
    meta = f["_meta"]
    assert meta["scroll_unrolled"] is True and meta["scroll_container"].startswith("div#app")
    assert meta["page_height"] > 2800  # 700px × 4セクション
    assert f["section_count"] == 4  # フッターは高さ80px未満なのでセクションに数えない
    assert f["body_font_size_px"] == 16
    assert meta["copyright_year"] == 2025  # 「© 2019–2025」の大きいほう
    assert meta["tech"]["css_grid"] is True and meta["tech"]["jquery"] is False


def test_normal_page_is_not_unrolled(results):
    meta = results[("tidy", "desktop")]["_meta"]
    assert meta["scroll_unrolled"] is False and meta["copyright_year"] is None


def test_sections_inside_main_are_counted(tmp_path):
    """header / main / footer の作りでも、main の中のセクションを1つずつ数える（v0.4.0）。"""
    url = (FIXTURES / "page_shell.html").resolve().as_uri()
    assert main(["--allow-local", "--out", str(tmp_path), "--delay", "0", "--viewports", "desktop", "--url", url]) == 0
    f = json.loads((tmp_path / "json" / "page-shell_desktop.json").read_text(encoding="utf-8"))["features"]
    assert f["section_count"] == 4
    assert 95 <= f["section_space_mean_px"] <= 115  # 上下 100px の padding（行の上下の余り分を含む）
    assert f["content_max_width_px"] < 800  # 箱は画面幅いっぱいでも、文字が描かれた幅（約40字）で測る


def test_first_view_counts_color_planes_and_css_drawn_boxes(tmp_path):
    """最初の画面いっぱいの色面（ヒーロー）と、影で形が見える箱を「埋まっている」と数える（v0.5.0）。"""
    url = (FIXTURES / "fv_css.html").resolve().as_uri()
    assert main(["--allow-local", "--out", str(tmp_path), "--delay", "0", "--viewports", "desktop", "--url", url]) == 0
    f = json.loads((tmp_path / "json" / "fv-css_desktop.json").read_text(encoding="utf-8"))["features"]
    assert f["fv_whitespace_ratio"] < 0.05
