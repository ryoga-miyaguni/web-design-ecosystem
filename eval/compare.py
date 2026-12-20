"""同じお題をスキルあり・なしで作ったページを、同じ計測と採点で比べる。

    uv run python eval/compare.py --export data/export_X.json --a eval/ab/baseline --b eval/ab/skill --out out/ab

出力: out/ab/compare.md と、各フォルダの評価（out/ab/<名前>/report.md）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

import evaluate  # noqa: E402


def run(folder: Path, export: Path, out: Path) -> list[dict]:
    pages = sorted(folder.glob("*.html"))
    evaluate.main([*map(str, pages), "--export", str(export), "--out", str(out)])
    return json.loads((out / "summary.json").read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--export", type=Path, required=True)
    ap.add_argument("--a", type=Path, required=True, help="比べる元（スキルなし）")
    ap.add_argument("--b", type=Path, required=True, help="比べる先（スキルあり）")
    ap.add_argument("--out", type=Path, default=Path("out/ab"))
    args = ap.parse_args(argv)
    a = {(r["name"], r["viewport"]): r for r in run(args.a, args.export, args.out / args.a.name)}
    b = {(r["name"], r["viewport"]): r for r in run(args.b, args.export, args.out / args.b.name)}
    lines = [f"# 比較：{args.a.name}（なし） vs {args.b.name}（あり）", "",
             "範囲内＝スキルの指示に対応する特徴のうち、優れたサイトの25〜75%点に入った数。確率＝優れたサイトらしさ。", "",
             "| ページ | 画面 | 範囲内（なし→あり） | 最低線（なし→あり） | 確率（なし→あり） |", "| --- | --- | --- | --- | --- |"]
    da, db = [], []
    for key in sorted(set(a) & set(b)):
        x, y = a[key], b[key]
        da.append(x["p_excellent"]); db.append(y["p_excellent"])
        ok = lambda r: "OK" if r["floor_ok"] else "×"
        lines.append(f"| {key[0]} | {key[1]} | {x['in_range']}/{x['key']} → {y['in_range']}/{y['key']} | {ok(x)} → {ok(y)} | "
                     f"{x['p_excellent']:.0%} → {y['p_excellent']:.0%} |")
    if da:
        ia = sum(a[k]["in_range"] for k in set(a) & set(b)); ib = sum(b[k]["in_range"] for k in set(a) & set(b))
        lines += ["", f"- 確率の平均：{sum(da) / len(da):.0%} → {sum(db) / len(db):.0%}",
                  f"- 範囲内の合計：{ia} → {ib}（{len(da)} ページ×画面）"]
    md = "\n".join(lines)
    (args.out / "compare.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
