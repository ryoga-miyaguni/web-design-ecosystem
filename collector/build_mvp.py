"""MVP用の計測リストを作る：優れたサイトからカテゴリごとの目標数を選び、普通のサイトと合わせる。

使い方:
    uv run python -m collector.build_mvp
    uv run python -m collector.build_mvp --quota corporate=100,lp_service=40,lp_store=50,lp_event=10

入力:  collector/lists/galleries/excellent.csv（collector.galleries の出力）
       collector/lists/ordinary/ordinary.csv  （collector.ordinary の出力）
出力:  collector/lists/mvp.csv（取り込み形式。measure ワークフローにこのパスを渡す）

優れたサイトは、カテゴリがギャラリーの分類で決まったもの（category_basis = gallery）を優先し、
その中から乱数の種を固定して選ぶ。普通のサイトは同じ目標数を ordinary.csv から使う。
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
from collections import defaultdict
from pathlib import Path

from collector.ordinary import parse_quota

FIELDS = ["url", "category", "source_name", "title", "listed_on", "award_name", "listing_url", "search_query", "search_rank", "category_basis"]
BASIS_ORDER = {"gallery": 0, "title": 1, "url": 2}


def read_sites(path: Path) -> dict[str, list[dict]]:
    """URLごとに行をまとめる（優れたサイトは出典ごとに1行あるため）。"""
    sites: dict[str, list[dict]] = defaultdict(list)
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            sites[row["url"]].append(row)
    return sites


def pick(sites: dict[str, list[dict]], quota: dict[str, int], rng: random.Random) -> tuple[list[dict], dict[str, int]]:
    by_cat: dict[str, list[str]] = defaultdict(list)
    for url, rows in sites.items():
        by_cat[rows[0]["category"]].append(url)
    chosen, counts = [], {}
    for cat, n in quota.items():
        urls = sorted(by_cat.get(cat, []))
        rng.shuffle(urls)
        urls.sort(key=lambda u: BASIS_ORDER.get(sites[u][0].get("category_basis", ""), 9))  # 安定ソート：根拠の確かなものを先に
        take = urls[:n]
        counts[cat] = len(take)
        for u in take:
            chosen.extend(sites[u])
    return chosen, counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MVP用の計測リストを作る")
    ap.add_argument("--excellent", type=Path, default=Path("collector/lists/galleries/excellent.csv"))
    ap.add_argument("--ordinary", type=Path, default=Path("collector/lists/ordinary/ordinary.csv"))
    ap.add_argument("--out", type=Path, default=Path("collector/lists/mvp.csv"))
    ap.add_argument("--quota", default="corporate=100,lp_service=40,lp_store=50,lp_event=10")
    ap.add_argument("--seed", type=int, default=20261220)
    args = ap.parse_args(argv)

    quota = parse_quota(args.quota)
    rng = random.Random(args.seed)
    ex_rows, ex_counts = pick(read_sites(args.excellent), quota, rng)
    od_rows, od_counts = pick(read_sites(args.ordinary), quota, rng)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in ex_rows + od_rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})

    print(f"優れたサイト: {sum(ex_counts.values())} 件 {ex_counts}")
    print(f"普通のサイト: {sum(od_counts.values())} 件 {od_counts}")
    print(f"出力: {args.out}")
    for name, counts in (("優れたサイト", ex_counts), ("普通のサイト", od_counts)):
        short = {k: quota[k] - v for k, v in counts.items() if v < quota[k]}
        if short:
            print(f"{name}で目標に届かなかったカテゴリ: {short}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
