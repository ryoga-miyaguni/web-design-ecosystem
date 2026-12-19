"""計測結果を Supabase（measurements テーブルと screenshots バケット）に保存する。

環境変数:
    SUPABASE_URL                 プロジェクトのURL
    SUPABASE_SERVICE_ROLE_KEY    Secret key（sb_secret_...）か旧 service_role キー。RLS を通過する。絶対に公開しないこと
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from supabase import Client, create_client


class Uploader:
    def __init__(self, client: Client):
        self.db = client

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
        rows = self.db.table("sites").select("id").eq("url", url).limit(1).execute().data
        if not rows:
            raise LookupError(f"sites に未登録のURLです: {url}（collector.import_listings で先に登録してください）")
        return rows[0]["id"]

    def save_measurement(self, result: dict) -> None:
        sid = self.site_id(result["url"])
        storage_path = None
        if result.get("screenshot"):
            host = urlsplit(result["url"]).netloc
            stamp = result["measured_at"][:10]
            storage_path = f"{host}/{stamp}_{result['viewport']}.png"
            data = Path(result["screenshot"]).read_bytes()
            bucket = self.db.storage.from_("screenshots")
            try:  # 新しいクライアント（キーワード引数）
                bucket.upload(storage_path, data, content_type="image/png", upsert=True)
            except TypeError:  # uv.lock で固定している 2.34 系（file_options の辞書）
                bucket.upload(storage_path, data, {"content-type": "image/png", "upsert": "true"})
        self.db.table("measurements").insert(
            {
                "site_id": sid,
                "viewport": result["viewport"],
                "status": result["status"],
                "error": result.get("error"),
                "extractor_version": result["extractor_version"],
                "features": result.get("features"),
                "screenshot_path": storage_path,
                "measured_at": result["measured_at"],
            }
        ).execute()
