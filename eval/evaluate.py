"""スキルで作ったページを、優れたサイトと同じ方法で計測して採点する。

    uv run python eval/evaluate.py eval/samples/*.html --export data/export_0.3.0.json --out out/eval

採点は2つ:
  1. 目安チェック：重要な特徴（優れた／普通の差が中程度以上）が、優れたサイトの25〜75%点に入っているか。
     入っていれば ◎、範囲外でも普通のサイトの中央値より優れた側なら ○、普通側なら ×
     最低線（本文の大きさ・行間・コントラスト）は別に合否を出す
  2. 優れたサイトらしさ：MVPのデータで学習したロジスティック回帰が出す「優れたサイトである確率」
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.mvp_analysis import prepare  # noqa: E402
from analysis.systematize import LABELS_JA, feature_cols, fmt, guidelines, load  # noqa: E402

# スキルの「必ず守ること」「推奨」に対応する特徴。差の大きさに関係なく、すべて採点する
RULES = [
    "heading_to_body_ratio", "section_space_mean_px", "section_space_std_px", "body_chars_per_line",
    "center_align_ratio", "content_max_width_px", "fv_whitespace_ratio",
]

FLOORS = {  # 最低線（差は出なかったが、どのサイトも満たしている）
    "body_font_size_px": (14, 18),
    "body_line_height_ratio": (1.5, 2.0),
    "body_contrast_ratio": (4.5, None),
}


def measure(paths: list[Path], out_dir: Path) -> pd.DataFrame:
    from playwright.sync_api import sync_playwright

    from extractor.measure import VIEWPORTS, measure_one

    rows = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-background-networking", "--no-first-run"])
        for path in paths:
            url = path.resolve().as_uri()
            for vp in VIEWPORTS:
                r = measure_one(browser, url, vp, out_dir)
                if r.status != "ok":
                    print(f"[error] {path.name} {vp}: {r.error}")
                    continue
                feats = {k: v for k, v in r.features.items() if not k.startswith("_")}
                rows.append({"url": url, "name": path.stem, "viewport": vp, "label": "excellent", **feats})
        browser.close()
    df, _ = prepare(pd.DataFrame(rows))
    return df


def judge(value, entry, taste_range=None) -> str:
    ex = entry["excellent"]
    if taste_range and "share" not in ex:
        ex = {"p25": taste_range[0], "p75": taste_range[1]}
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    if "share" in ex:
        return ""
    if ex["p25"] <= value <= ex["p75"]:
        return "◎"
    better = value > entry["ordinary_p50"] if entry["cliffs_delta"] > 0 else value < entry["ordinary_p50"]
    return "○" if better else "×"


def train(ref: pd.DataFrame, cols: list[str]) -> dict:
    models = {}
    for vp, d in ref.groupby("viewport"):
        usable = [c for c in cols if d[c].notna().mean() >= 0.5]
        m = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=1.0, max_iter=2000))
        X, y = d[usable].to_numpy(dtype=float), (d["label"] == "excellent").astype(int)
        # 目盛り：計測データのサイト自身の確率（交差検証で、学習に使っていない分割で出す）
        cv = cross_val_predict(m, X, y, cv=StratifiedKFold(5, shuffle=True, random_state=0), method="predict_proba")[:, 1]
        scale = {lab: float(np.median(cv[(y == (lab == "excellent")).to_numpy()])) for lab in ["excellent", "ordinary"]}
        m.fit(X, y)
        models[vp] = (m, usable, scale)
    return models


# 系統ごとの範囲で判定する特徴（表現の強さの軸に入っていて、テイストで目安が変わるもの）
TASTE_FEATURES = {"heading_to_body_ratio", "section_space_mean_px", "section_space_std_px"}


def page_taste(url: str) -> str | None:
    import re
    from urllib.parse import unquote, urlsplit
    html = Path(unquote(urlsplit(url).path)).read_text(encoding="utf-8", errors="ignore")[:4000]
    m = re.search(r'<html[^>]*data-taste="([a-z-]+)"', html)
    return m.group(1).replace("-", "_") if m else None


def report(samples: pd.DataFrame, g: dict, models: dict, tastes: dict | None = None) -> tuple[str, list[dict]]:
    lines = ["# スキル出力の評価", "",
             "採点する特徴はスキルの指示に対応するもの。ページに data-taste があれば、見出しの比と余白はその系統の優れたサイトの範囲で判定する。◎ 優れたサイトの25〜75%点に入る／○ 範囲外だが普通のサイトより優れた側／× 普通のサイト側。",
             "確率は「優れたサイトである確率」（MVPの優れた／普通のサイトで学習したロジスティック回帰）。", ""]
    summary = []
    for vp, d in samples.groupby("viewport"):
        feats = g["viewports"][vp]["features"]
        key = [c for c in RULES if c in feats]
        m, usable, scale = models[vp]
        probs = m.predict_proba(d[usable].to_numpy(dtype=float))[:, 1]
        lines += [f"## {vp}", "",
                  f"目盛り：計測データの優れたサイトの確率は中央値 {scale['excellent']:.0%}、普通のサイトは {scale['ordinary']:.0%}。", "", "| ページ | " + " | ".join(LABELS_JA[c] for c in key) + " | 最低線 | 優れたサイトらしさ |",
                  "| --- |" + " --- |" * (len(key) + 2)]
        for (_, row), prob in zip(d.iterrows(), probs):
            cells = []
            hits = 0
            q = (tastes or {}).get(page_taste(row["url"]))
            for c in key:
                tr = q["ranges"].get(vp, {}).get(c) if q and c in TASTE_FEATURES else None
                j = judge(row.get(c), feats[c], tr)
                hits += j == "◎"
                cells.append(f"{fmt(row.get(c))} {j}")
            floor_ng = [LABELS_JA[c] for c, (lo, hi) in FLOORS.items()
                        if pd.notna(row.get(c)) and ((lo is not None and row[c] < lo) or (hi is not None and row[c] > hi))]
            lines.append(f"| {row['name']}{'（' + q['name'] + '）' if q else ''} | " + " | ".join(cells) + f" | {'OK' if not floor_ng else '× ' + '・'.join(floor_ng)} | {prob:.0%} |")
            summary.append({"name": row["name"], "viewport": vp, "in_range": hits, "key": len(key),
                            "floor_ok": not floor_ng, "p_excellent": float(prob)})
        lines.append("")
    return "\n".join(lines), summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pages", nargs="+", type=Path)
    ap.add_argument("--export", type=Path, required=True, help="MVPの計測の書き出し（目安とモデルの学習に使う）")
    ap.add_argument("--out", type=Path, default=Path("out/eval"))
    args = ap.parse_args(argv)
    ref = load(args.export)
    g = guidelines(ref)
    cols = feature_cols(ref)
    models = train(ref, cols)
    args.out.mkdir(parents=True, exist_ok=True)
    samples = measure(args.pages, args.out)
    from analysis.systematize import taste_axes
    tastes = {q["id"]: q for q in taste_axes(ref)["quadrants"]}
    md, summary = report(samples, g, models, tastes)
    (args.out / "report.md").write_text(md, encoding="utf-8")
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    samples.to_csv(args.out / "features.csv", index=False)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
