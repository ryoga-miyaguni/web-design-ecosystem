"""計測結果を Supabase（measurements テーブルと screenshots バケット）に保存する。

環境変数:
    SUPABASE_URL                 プロジェクトのURL
    SUPABASE_SERVICE_ROLE_KEY    Secret key（sb_secret_...）か旧 service_role キー。RLS を通過する。絶対に公開しないこと

保存で一時的なエラー（520 など）が出ても計測全体は止めない。何度か待って再試行し、
スクリーンショットの保存だけが失敗した場合は、数値だけを保存して続ける。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Callable, TypeVar

from supabase import Client, create_client

from extractor.urls import slug_for

T = TypeVar("T")


def retry(fn: Callable[[], T], what: str, tries: int = 3, wait: float = 5.0, sleep: Callable[[float], None] = time.sleep) -> T:
    """一時的なエラーに備えて、待ちながら tries 回まで試す。最後の失敗はそのまま投げる。"""
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # supabase / httpx / storage3 の例外はまちまちなので広く受ける
            if i == tries - 1:
                raise
            print(f"  {what}に失敗しました（{type(e).__name__}）。{wait * (i + 1):.0f}秒後に再試行します", file=sys.stderr, flush=True)
            sleep(wait * (i + 1))
    raise AssertionError("unreachable")


class Uploader:
    def __init__(self, client: Client, sleep: Callable[[float], None] = time.sleep):
        self.db = client
        self.sleep = sleep
        self._site_ids: dict[str, int] = {}

    @classmethod
    def from_env(cls) -> "Uploader":
        from dotenv import load_dotenv

        load_dotenv()
        url = os.environ.get("SUPABASE_URL")
        key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        if not url or not key:
            raise SystemExit("SUPABASE_URL と SUPABASE_SERVICE_ROLE_KEY を .env に設定してください")
        return cls(create_client(url, key))

    def site_id(self, url: str) -> int:
        """sites に登録済みのサイトのIDを返す。未登録ならエラー（先に collector で登録する）。"""
        if url not in self._site_ids:
            rows = retry(lambda: self.db.table("sites").select("id").eq("url", url).limit(1).execute().data, "サイトの照会", sleep=self.sleep)
            if not rows:
                raise LookupError(f"sites に未登録のURLです: {url}（collector.import_listings で先に登録してください）")
            self._site_ids[url] = rows[0]["id"]
        return self._site_ids[url]

    def measured(self, version: str) -> set[tuple[str, str]]:
        """この版で計測済み（成功・失敗とも）の (URL, 画面幅)。--skip-measured で飛ばすために使う。"""
        done: set[tuple[str, str]] = set()
        start = 0
        while True:
            rows = retry(
                lambda: self.db.table("measurements").select("viewport, sites(url)").eq("extractor_version", version)
                .range(start, start + 999).execute().data,
                "計測済みの照会",
                sleep=self.sleep,
            )
            for r in rows:
                if r.get("sites"):
                    done.add((r["sites"]["url"], r["viewport"]))
            if len(rows) < 1000:
                return done
            start += 1000

    def _upload_screenshot(self, path: str, data: bytes) -> None:
        bucket = self.db.storage.from_("screenshots")
        try:  # 新しいクライアント（キーワード引数）
            bucket.upload(path, data, content_type="image/png", upsert=True)
        except TypeError:  # uv.lock で固定している 2.34 系（file_options の辞書）
            bucket.upload(path, data, {"content-type": "image/png", "upsert": "true"})

    def save_measurement(self, result: dict) -> None:
        sid = self.site_id(result["url"])
        storage_path = None
        if result.get("screenshot"):
            stamp = result["measured_at"][:10]
            path = f"{slug_for(result['url'])}/{stamp}_{result['viewport']}.png"
            data = Path(result["screenshot"]).read_bytes()
            try:
                retry(lambda: self._upload_screenshot(path, data), "スクリーンショットの保存", sleep=self.sleep)
                storage_path = path
            except Exception as e:
                # 数値は保存できるので、スクリーンショットだけ諦めて続ける（成果物の out/ には残っている）
                print(f"  スクリーンショットを保存できませんでした（{type(e).__name__}）。数値だけ保存します: {result['url']}", file=sys.stderr, flush=True)
        row = {
            "site_id": sid,
            "viewport": result["viewport"],
            "status": result["status"],
            "error": result.get("error"),
            "extractor_version": result["extractor_version"],
            "features": result.get("features"),
            "screenshot_path": storage_path,
            "measured_at": result["measured_at"],
        }
        retry(lambda: self.db.table("measurements").insert(row).execute(), "計測結果の保存", sleep=self.sleep)
