"""トップページを開いて20特徴量を計測し、サイトごとのJSONとスクリーンショットを出力する。

使い方:
    uv run python -m extractor.measure --url https://example.com/
    uv run python -m extractor.measure --csv data/sites.csv --out out/
    uv run python -m extractor.measure --csv data/sites.csv --upload   # Supabase にも保存

CSV は url 列を必ず持つこと（collector/templates/listings_template.csv と同じ形でよい）。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

from extractor.image_features import color_features

EXTRACTOR_VERSION = "0.2.1"
PAGE_JS = (Path(__file__).parent / "page_features.js").read_text(encoding="utf-8")

VIEWPORTS = {
    "desktop": {"width": 1440, "height": 900, "is_mobile": False},
    "mobile": {"width": 390, "height": 844, "is_mobile": True},
}
# 極端に長いページでスクリーンショットが重くなりすぎないよう、高さの上限を決める
MAX_SCREENSHOT_HEIGHT = 20000
# Cookie バナーなどを閉じるボタンの文言（完全一致）
DISMISS_TEXTS = ["同意する", "同意して閉じる", "すべて同意", "OK", "閉じる", "Accept", "Accept all", "I agree", "Agree"]
# ボット確認ページ（Cloudflare などの待機画面）の目印。突破はせず、自然に抜けなければ計測エラーにする
CHALLENGE_TITLES = re.compile(r"しばらくお待ちください|Just a moment|Attention Required|Checking your browser|Access denied|アクセスが拒否", re.I)
CHALLENGE_SELECTOR = "#challenge-form, #challenge-running, iframe[src*='challenges.cloudflare.com'], #cf-wrapper"
CHALLENGE_WAIT_MS = 10000


class BotChallengeError(RuntimeError):
    """ボット確認ページが表示され、実際のページを計測できなかった。"""


def is_challenge(page: Page) -> bool:
    try:
        return bool(CHALLENGE_TITLES.search(page.title() or "")) or page.locator(CHALLENGE_SELECTOR).count() > 0
    except PlaywrightError:
        return False


def normalize_url(url: str) -> str:
    """トップページのURLに正規化する（クエリ・パスは落とす）。"""
    parts = urlsplit(url.strip())
    scheme = parts.scheme or "https"
    host = (parts.netloc or parts.path).lower()
    return f"{scheme}://{host}/"


def slug_for(url: str) -> str:
    parts = urlsplit(url)
    base = parts.netloc or Path(parts.path).stem  # file:// のテスト用ページはファイル名を使う
    return re.sub(r"[^a-z0-9.-]+", "-", base.lower()).strip("-") or "page"


@dataclass
class Result:
    url: str
    viewport: str
    status: str
    features: dict | None
    screenshot: str | None
    error: str | None
    measured_at: str

    def to_json(self) -> dict:
        return {
            "url": self.url,
            "viewport": self.viewport,
            "status": self.status,
            "extractor_version": EXTRACTOR_VERSION,
            "features": self.features,
            "screenshot": self.screenshot,
            "error": self.error,
            "measured_at": self.measured_at,
        }


def dismiss_overlays(page: Page) -> None:
    """固定表示の Cookie バナーなどを、よくある文言のボタンで閉じる。見つからなければ何もしない。"""
    for text in DISMISS_TEXTS:
        try:
            btn = page.get_by_role("button", name=text, exact=True).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=1500)
                page.wait_for_timeout(400)
                return
        except PlaywrightError:
            continue


def scroll_through(page: Page) -> None:
    """遅延読み込みやスクロール連動の表示を発火させるため、最後まで少しずつスクロールして戻る。"""
    page.evaluate(
        """async () => {
            const step = Math.round(window.innerHeight * 0.8);
            for (let i = 0; i < 80; i++) {
                const before = window.scrollY;
                window.scrollBy(0, step);
                await new Promise(r => setTimeout(r, 150));
                if (window.scrollY === before) break;
            }
            window.scrollTo(0, 0);
        }"""
    )
    page.wait_for_timeout(1000)


def measure_one(browser, url: str, viewport: str, out_dir: Path) -> Result:
    vp = VIEWPORTS[viewport]
    now = datetime.now(timezone.utc).isoformat()
    context = browser.new_context(
        viewport={"width": vp["width"], "height": vp["height"]},
        device_scale_factor=1,
        is_mobile=vp["is_mobile"],
        has_touch=vp["is_mobile"],
        locale="ja-JP",
    )
    page = context.new_page()
    try:
        page.goto(url, wait_until="load", timeout=45000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PlaywrightError:
            pass  # 常に通信し続けるページもあるので、待ちきれなくても続ける
        if is_challenge(page):
            # 自動で抜ける待機画面もあるので一度だけ待つ。抜けなければ計測しない
            page.wait_for_timeout(CHALLENGE_WAIT_MS)
            if is_challenge(page):
                raise BotChallengeError(f"ボット確認ページが表示されたため計測できません（title: {page.title()[:60]}）")
        dismiss_overlays(page)
        scroll_through(page)

        dom = page.evaluate(PAGE_JS)

        shot_dir = out_dir / "screenshots"
        shot_dir.mkdir(parents=True, exist_ok=True)
        shot_path = shot_dir / f"{slug_for(url)}_{viewport}.png"
        height = min(dom["_meta"]["page_height"], MAX_SCREENSHOT_HEIGHT)
        page.screenshot(
            path=str(shot_path),
            full_page=True,
            clip={"x": 0, "y": 0, "width": vp["width"], "height": height},
            animations="disabled",
        )

        features = {**dom, **color_features(shot_path)}
        return Result(url, viewport, "ok", features, str(shot_path), None, now)
    except Exception as e:  # 1サイトの失敗で全体を止めない
        return Result(url, viewport, "error", None, None, f"{type(e).__name__}: {e}"[:1000], now)
    finally:
        context.close()


def read_urls(args) -> list[str]:
    urls = list(args.url or [])
    if args.csv:
        with open(args.csv, newline="", encoding="utf-8") as f:
            urls += [row["url"] for row in csv.DictReader(f) if row.get("url")]
    seen, out = set(), []
    for u in map(normalize_url, urls):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="トップページのデザイン特徴量を計測する")
    ap.add_argument("--url", action="append", help="計測するURL（複数指定可）")
    ap.add_argument("--csv", help="url 列を持つCSV")
    ap.add_argument("--out", default="out", help="出力先フォルダ")
    ap.add_argument("--viewports", default="desktop,mobile")
    ap.add_argument("--delay", type=float, default=3.0, help="ページを開く間隔（秒）")
    ap.add_argument("--upload", action="store_true", help="結果を Supabase に保存する")
    ap.add_argument("--allow-local", action="store_true", help="file:// や localhost のURLを正規化せずに使う（テスト用）")
    args = ap.parse_args(argv)

    urls = (args.url or []) if args.allow_local else read_urls(args)
    if not urls:
        ap.error("--url か --csv でURLを指定してください")
    viewports = [v.strip() for v in args.viewports.split(",") if v.strip()]
    out_dir = Path(args.out)
    (out_dir / "json").mkdir(parents=True, exist_ok=True)

    uploader = None
    if args.upload:
        from extractor.upload import Uploader

        uploader = Uploader.from_env()

    ok = err = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ.get("CHROME_PATH") or None,
            args=["--disable-background-networking", "--no-first-run"],
        )
        first = True
        for url in urls:
            for vp in viewports:
                if not first:
                    time.sleep(args.delay)
                first = False
                res = measure_one(browser, url, vp, out_dir)
                path = out_dir / "json" / f"{slug_for(url)}_{vp}.json"
                path.write_text(json.dumps(res.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
                if uploader:
                    uploader.save_measurement(res.to_json())
                if res.status == "ok":
                    ok += 1
                else:
                    err += 1
                print(f"[{res.status}] {vp:7s} {url}" + (f"  {res.error}" if res.error else ""), flush=True)
        browser.close()

    print(f"done: ok={ok} error={err}")
    # 一部のサイトの失敗（ボット確認ページなど）では全体を失敗にしない。全滅のときだけ失敗にする
    return 0 if ok > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
