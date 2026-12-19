"""出典ごとの掲載リスト（CSV）を Supabase の sites と source_listings に取り込む。

使い方:
    uv run python -m collector.import_listings data/listings.csv
    uv run python -m collector.import_listings data/listings.csv --dry-run   # 検証だけ

CSV の列（templates/listings_template.csv を参照）:
    url            計測するページのURL（必須）。クエリとフラグメントは落とし、パスは残す
    category       lp_event / lp_store / lp_service / corporate（必須）
    source_name    sources.name と同じ表記（必須）。検索で見つけたサイトは「ジャンル検索」
    title          サイト名（任意）
    listed_on      掲載・受賞日 YYYY-MM-DD（任意）
    award_name     受賞名（任意）
    listing_url    出典側の掲載ページURL（任意）
    search_query   検索クエリ（検索の場合）
    search_rank    検索順位 1〜100（検索の場合）
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from urllib.parse import urlsplit

from extractor.urls import normalize_url

CATEGORIES = {"lp_event", "lp_store", "lp_service", "corporate"}
REQUIRED = ["url", "category", "source_name"]


def read_rows(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    problems = []
    for i, row in enumerate(rows, start=2):  # ヘッダーが1行目
        for col in REQUIRED:
            if not (row.get(col) or "").strip():
                problems.append(f"{i}行目: {col} が空です")
        if row.get("category") and row["category"] not in CATEGORIES:
            problems.append(f"{i}行目: category が不正です（{row['category']}）")
        rank = (row.get("search_rank") or "").strip()
        if rank and not (rank.isdigit() and 1 <= int(rank) <= 100):
            problems.append(f"{i}行目: search_rank は 1〜100 の整数にしてください")
        row["url"] = normalize_url(row.get("url", ""))
    if problems:
        raise SystemExit("CSVに問題があります:\n" + "\n".join(problems))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="掲載リストCSVを Supabase に取り込む")
    ap.add_argument("csv")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    rows = read_rows(args.csv)
    print(f"{len(rows)} 行を確認しました（サイト {len({r['url'] for r in rows})} 件）")
    if args.dry_run:
        return 0

    from dotenv import load_dotenv
    from supabase import create_client

    load_dotenv()

    db = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    sources = {s["name"]: s["id"] for s in db.table("sources").select("id,name").execute().data}
    unknown = sorted({r["source_name"] for r in rows} - sources.keys())
    if unknown:
        raise SystemExit(f"sources に無い出典名があります: {unknown}")

    # サイトをまとめて登録（URLが既にあれば title と category を更新）
    site_rows = {}
    for r in rows:
        site_rows[r["url"]] = {
            "url": r["url"],
            "domain": urlsplit(r["url"]).netloc,
            "category": r["category"],
            "title": (r.get("title") or "").strip() or None,
        }
    saved = db.table("sites").upsert(list(site_rows.values()), on_conflict="url").execute().data
    site_ids = {s["url"]: s["id"] for s in saved}

    listings = []
    for r in rows:
        listings.append(
            {
                "site_id": site_ids[r["url"]],
                "source_id": sources[r["source_name"]],
                "listed_on": (r.get("listed_on") or "").strip() or None,
                "award_name": (r.get("award_name") or "").strip() or None,
                "listing_url": (r.get("listing_url") or "").strip() or None,
                "search_query": (r.get("search_query") or "").strip() or None,
                "search_rank": int(r["search_rank"]) if (r.get("search_rank") or "").strip() else None,
            }
        )
    db.table("source_listings").upsert(listings, on_conflict="site_id,source_id").execute()
    print(f"取り込み完了: sites {len(site_ids)} 件、source_listings {len(listings)} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
