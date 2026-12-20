"""体系化：優れたサイトの計測値から「数値の目安」と「テイストの系統」を作る。

  1. 目安：特徴ごとに、優れたサイトの分布（10/25/50/75/90%点）を画面幅別・カテゴリ別に出す。
     推奨範囲は 25〜75%点（優れたサイトの真ん中半分）。普通のサイトの中央値と差の大きさも並べる
  2. 系統：優れたサイト（desktop）を見た目の特徴でクラスタに分け、各系統の特徴と代表サイトを出す

    uv run python -m analysis.systematize --export data/export_0.3.0.json --out out/systematize

出力: guidelines.json（スキルが読む数値の目安）、guidelines.md、clusters.json、clusters.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score

from analysis.mvp_analysis import (
    DERIVED, FEATURES, MEDIUM_EFFECT, cliffs_delta, load_from_export, prepare, quality_filter,
)

MIN_GROUP = 20  # カテゴリ別の目安を出す最小件数
QUANTILES = [0.1, 0.25, 0.5, 0.75, 0.9]

LABELS_JA = {
    "body_font_size_px": "本文の文字サイズ（px）",
    "body_line_height_ratio": "本文の行間（文字サイズの倍率）",
    "body_letter_spacing_em": "本文の字間（em）",
    "heading_to_body_ratio": "見出しと本文の文字サイズ比",
    "font_size_levels": "文字サイズの段階数",
    "font_family_count": "書体の数",
    "body_chars_per_line": "本文1行の文字数",
    "color_count_95": "画面の95%を占める色の数",
    "bg_lightness": "背景の明るさ（0〜1）",
    "mean_saturation": "平均の彩度（0〜1）",
    "accent_area_ratio": "アクセント色の面積比",
    "body_contrast_ratio": "本文と背景のコントラスト比",
    "fv_whitespace_ratio": "ファーストビューの余白率",
    "content_max_width_px": "コンテンツの最大幅（px）",
    "section_count": "セクション数",
    "section_space_mean_px": "セクション内の上下余白の平均（px）",
    "section_space_std_px": "セクション内の上下余白のばらつき（px）",
    "center_align_ratio": "中央揃えの文字の割合",
    "image_area_ratio": "画像の面積比",
    "radius_distinct_count": "角丸の種類数",
    "radius_mode_is_pill": "丸ボタン型の角丸が最多のサイトの割合",
    "motion_element_count": "アニメーションする要素の数",
    "transition_element_ratio": "トランジション付き要素の割合",
}

# 系統分けに使う「見た目の印象」を決める特徴。
# 分布が偏る量は log をとり、外れ値に引っぱられないよう順位で標準化する
CLUSTER_FEATURES = [
    "bg_lightness", "mean_saturation", "color_count_95", "accent_area_ratio", "image_area_ratio",
    "heading_to_body_ratio", "fv_whitespace_ratio", "content_max_width_px", "section_space_mean_px",
    "center_align_ratio", "font_family_count", "motion_element_count",
]
LOG_FEATURES = {"motion_element_count", "section_space_mean_px", "heading_to_body_ratio", "color_count_95"}


def load(export: Path) -> pd.DataFrame:
    df = load_from_export(export)
    raw = json.loads(export.read_text(encoding="utf-8"))
    cats = {r["url"]: r.get("category") for r in raw}
    df["category"] = df["url"].map(cats)
    df, _ = quality_filter(df)
    df, _ = prepare(df)
    return df


def feature_cols(df: pd.DataFrame) -> list[str]:
    cols = []
    for f in FEATURES:
        name = DERIVED[f][0] if f in DERIVED else f
        if name in df.columns:
            cols.append(name)
    return cols


# ---------------------------------------------------------------- 1. 数値の目安
def describe(values: pd.Series) -> dict | None:
    v = values.dropna().astype(float)
    if len(v) == 0:
        return None
    q = v.quantile(QUANTILES).tolist()
    return {"n": int(len(v)), "p10": q[0], "p25": q[1], "p50": q[2], "p75": q[3], "p90": q[4]}


def guidelines(df: pd.DataFrame) -> dict:
    cols = feature_cols(df)
    out: dict = {"recommended_range": "p25〜p75（優れたサイトの真ん中半分）", "viewports": {}}
    for vp, d in df.groupby("viewport"):
        exc, ordi = d[d.label == "excellent"], d[d.label == "ordinary"]
        feats = {}
        for c in cols:
            x, y = exc[c].dropna().astype(float), ordi[c].dropna().astype(float)
            if len(x) < 5 or len(y) < 5:
                continue
            delta = cliffs_delta(x.values, y.values)
            entry = {
                "label": LABELS_JA.get(c, c),
                "excellent": describe(exc[c]),
                "ordinary_p50": float(y.median()),
                "cliffs_delta": round(delta, 3),
                "key": abs(delta) >= MEDIUM_EFFECT,
                "by_category": {},
            }
            if c == "radius_mode_is_pill":  # 0/1 の量は割合で表す
                entry["excellent"] = {"n": int(len(x)), "share": float(x.mean())}
                entry["ordinary_p50"] = float(y.mean())
            for cat, g in exc.groupby("category"):
                if len(g) >= MIN_GROUP and c != "radius_mode_is_pill":
                    entry["by_category"][cat] = describe(g[c])
            feats[c] = entry
        out["viewports"][vp] = {"n_excellent": int(len(exc)), "n_ordinary": int(len(ordi)), "features": feats}
    return out


def fmt(v: float) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    a = abs(v)
    if a >= 100:
        return f"{v:.0f}"
    if a >= 10:
        return f"{v:.1f}"
    if a >= 1:
        return f"{v:.2f}"
    return f"{v:.3f}"


def guidelines_md(g: dict) -> str:
    lines = ["# 数値の目安（優れたサイトの分布から）", "",
             "推奨範囲は優れたサイトの25〜75%点。「重要」は優れた／普通の差が中程度以上（|Cliff's delta| ≥ 0.33）の特徴。", ""]
    for vp, v in g["viewports"].items():
        lines += [f"## {vp}（優れた {v['n_excellent']} 件、普通 {v['n_ordinary']} 件）", "",
                  "| 特徴 | 推奨範囲（25〜75%） | 中央値 | 普通の中央値 | 差の大きさ | 重要 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        items = sorted(v["features"].items(), key=lambda kv: -abs(kv[1]["cliffs_delta"]))
        for c, e in items:
            ex = e["excellent"]
            if "share" in ex:
                rng, med = "-", f"{ex['share']:.0%}"
                om = f"{e['ordinary_p50']:.0%}"
            else:
                rng, med, om = f"{fmt(ex['p25'])}〜{fmt(ex['p75'])}", fmt(ex["p50"]), fmt(e["ordinary_p50"])
            lines.append(f"| {e['label']} | {rng} | {med} | {om} | {e['cliffs_delta']:+.2f} | {'◎' if e['key'] else ''} |")
        cats = sorted({cat for e in v["features"].values() for cat in e["by_category"]})
        if cats:
            lines += ["", f"### カテゴリ別の推奨範囲（{vp}、{MIN_GROUP}件以上のカテゴリ、重要な特徴のみ）", "",
                      "| 特徴 | " + " | ".join(cats) + " |", "| --- |" + " --- |" * len(cats)]
            for c, e in items:
                if not e["key"] or not e["by_category"]:
                    continue
                cells = []
                for cat in cats:
                    d = e["by_category"].get(cat)
                    cells.append(f"{fmt(d['p25'])}〜{fmt(d['p75'])}（{d['n']}件）" if d else "-")
                lines.append(f"| {e['label']} | " + " | ".join(cells) + " |")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 2. テイストの系統
def cluster_matrix(d: pd.DataFrame) -> tuple[np.ndarray, list[str]]:
    cols = [c for c in CLUSTER_FEATURES if c in d.columns]
    X = d[cols].astype(float).copy()
    for c in cols:
        if c in LOG_FEATURES:
            X[c] = np.log1p(X[c].clip(lower=0))
        X[c] = X[c].fillna(X[c].median())
        r = X[c].rank(pct=True)  # 順位で 0〜1 にそろえる（外れ値に強い）
        X[c] = (r - r.mean()) / (r.std() or 1)
    return X.values, cols


def name_cluster(z: dict) -> str:
    """系統の中央値が全体よりどちらに寄っているかから、仮の名前をつける（人が後で直す前提）。"""
    parts = []
    if z.get("bg_lightness", 0) < -0.6:
        parts.append("ダーク")
    if z.get("mean_saturation", 0) > 0.5 or z.get("accent_area_ratio", 0) > 0.5:
        parts.append("鮮やか")
    elif z.get("mean_saturation", 0) < -0.5:
        parts.append("モノトーン")
    if z.get("image_area_ratio", 0) > 0.5:
        parts.append("写真主体")
    elif z.get("image_area_ratio", 0) < -0.5:
        parts.append("文字主体")
    if z.get("heading_to_body_ratio", 0) > 0.5:
        parts.append("大見出し")
    if z.get("section_space_mean_px", 0) > 0.5 or z.get("fv_whitespace_ratio", 0) > 0.5:
        parts.append("余白広め")
    elif z.get("section_space_mean_px", 0) < -0.5:
        parts.append("詰め気味")
    if z.get("motion_element_count", 0) > 0.5:
        parts.append("動き多め")
    if z.get("center_align_ratio", 0) > 0.5:
        parts.append("中央揃え")
    return "・".join(parts[:4]) or "標準"


# 系統は「はっきり分かれた塊」ではなく連続的に広がっていた（シルエット係数 0.11 前後）。
# 主成分を見ると、ばらつきの大きい軸は「色の強さ」と「表現の強さ」だったので、
# この2軸で4つの系統（象限）に分けて、スキルで選べるテイストにする
AXES = {
    "color": ["mean_saturation", "accent_area_ratio", "color_count_95"],
    "expression": ["heading_to_body_ratio", "section_space_mean_px", "motion_element_count", "font_family_count"],
}
QUADRANTS = {
    (False, False): ("quiet_mono", "静かなモノトーン", "色を抑え、文字と余白は控えめ。落ち着いた・誠実な印象"),
    (False, True): ("bold_mono", "大胆なモノトーン", "色を抑え、大きな見出し・広い余白・動きで見せる。洗練・先進的な印象"),
    (True, False): ("quiet_color", "色で見せる標準型", "色や写真を効かせ、見出しや余白は標準的。親しみ・にぎわいの印象"),
    (True, True): ("bold_color", "色も表現も大胆", "色・大きな見出し・余白・動きを全部効かせる。華やか・遊び心の印象"),
}


def taste_axes(df: pd.DataFrame, viewport: str = "desktop") -> dict:
    d = df[(df.viewport == viewport) & (df.label == "excellent")].reset_index(drop=True)
    X, cols = cluster_matrix(d)
    Z = pd.DataFrame(X, columns=cols)
    score = {a: Z[[c for c in fs if c in cols]].mean(axis=1) for a, fs in AXES.items()}
    d["color_score"], d["expression_score"] = score["color"], score["expression"]
    hi_c = d["color_score"] > d["color_score"].median()
    hi_e = d["expression_score"] > d["expression_score"].median()
    out = {"viewport": viewport, "n": int(len(d)), "axes": AXES, "quadrants": []}
    for key, (qid, name, desc) in QUADRANTS.items():
        g = d[(hi_c == key[0]) & (hi_e == key[1])]
        # 代表は象限の中でも軸から離れた（特徴がはっきりした）サイト
        strength = (g["color_score"] - d["color_score"].median()).abs() + (g["expression_score"] - d["expression_score"].median()).abs()
        reps = g.loc[strength.sort_values(ascending=False).index[:6], "url"].tolist()
        # 系統ごとの範囲（25〜75%点）。スマホは同じサイトの mobile の計測から出す
        ranges = {}
        for vp in ["desktop", "mobile"]:
            rows = df[(df.viewport == vp) & (df.label == "excellent") & df["url"].isin(g["url"])]
            ranges[vp] = {c: [float(rows[c].quantile(.25)), float(rows[c].quantile(.75))]
                          for c in feature_cols(rows) if rows[c].notna().sum() >= 10}
        out["quadrants"].append({
            "id": qid, "name": name, "description": desc, "size": int(len(g)), "ranges": ranges,
            "medians": {c: float(g[c].median()) for c in feature_cols(d) if c in g},
            "categories": g["category"].value_counts().to_dict(),
            "modern_tech_mean": float(g["meta_modern_tech_score"].mean()) if "meta_modern_tech_score" in g else None,
            "representatives": reps,
        })
    return out


def taste_md(t: dict) -> str:
    show = ["mean_saturation", "accent_area_ratio", "color_count_95", "heading_to_body_ratio",
            "section_space_mean_px", "motion_element_count", "font_family_count", "image_area_ratio",
            "content_max_width_px", "center_align_ratio", "body_chars_per_line"]
    qs = t["quadrants"]
    lines = ["# テイストの系統（色の強さ × 表現の強さ）", "",
             f"{t['viewport']} の優れたサイト {t['n']} 件。色の強さ＝{'・'.join(LABELS_JA[c] for c in t['axes']['color'])}、"
             f"表現の強さ＝{'・'.join(LABELS_JA[c] for c in t['axes']['expression'])}（どちらも順位で標準化した平均）。"
             "それぞれ中央値で2つに分けた。", "",
             "| 特徴（中央値） | " + " | ".join(q["name"] for q in qs) + " |", "| --- |" + " --- |" * len(qs)]
    lines.append("| 件数 | " + " | ".join(str(q["size"]) for q in qs) + " |")
    for c in show:
        lines.append(f"| {LABELS_JA[c]} | " + " | ".join(fmt(q["medians"].get(c)) for q in qs) + " |")
    lines.append("| 新しめの技術スコア（平均） | " + " | ".join(fmt(q["modern_tech_mean"]) for q in qs) + " |")
    lines.append("")
    for q in qs:
        lines += [f"## {q['name']}（{q['size']}件）", "", q["description"], "",
                  "- カテゴリ：" + "、".join(f"{k} {v}" for k, v in q["categories"].items()),
                  "- 代表サイト（特徴がはっきりした順）：", *[f"  - {u}" for u in q["representatives"]], ""]
    return "\n".join(lines)


def clusters(df: pd.DataFrame, viewport: str = "desktop", k_range=range(3, 7), seed: int = 0) -> dict:
    d = df[(df.viewport == viewport) & (df.label == "excellent")].reset_index(drop=True)
    X, cols = cluster_matrix(d)
    scores = {}
    for k in k_range:
        km = KMeans(n_clusters=k, n_init=20, random_state=seed).fit(X)
        scores[k] = float(silhouette_score(X, km.labels_))
    best = max(scores, key=scores.get)
    km = KMeans(n_clusters=best, n_init=20, random_state=seed).fit(X)
    d["cluster"] = km.labels_
    result = {"viewport": viewport, "n": int(len(d)), "k": best, "silhouette": scores, "features": cols, "clusters": []}
    for c in range(best):
        idx = np.where(km.labels_ == c)[0]
        center = km.cluster_centers_[c]
        z = {f: round(float(center[i]), 2) for i, f in enumerate(cols)}
        dist = np.linalg.norm(X[idx] - center, axis=1)
        reps = d.iloc[idx[np.argsort(dist)[:6]]]["url"].tolist()
        g = d.iloc[idx]
        medians = {f: float(g[f].median()) for f in cols}
        result["clusters"].append({
            "id": int(c), "name": name_cluster(z), "size": int(len(idx)), "z": z, "medians": medians,
            "categories": g["category"].value_counts().to_dict(), "representatives": reps,
        })
    result["clusters"].sort(key=lambda r: -r["size"])
    return result


def clusters_md(r: dict) -> str:
    lines = ["# テイストの系統（優れたサイトのクラスタ）", "",
             f"{r['viewport']} の優れたサイト {r['n']} 件を、見た目の印象を決める {len(r['features'])} 特徴で k-means に分けた。"
             f"クラスタ数はシルエット係数が最も高い {r['k']} を選んだ"
             f"（{', '.join(f'k={k}: {v:.3f}' for k, v in r['silhouette'].items())}）。",
             "名前は全体の中央値からの偏りで機械的につけた仮のもの。偏りは順位で標準化した値（±0.5 以上を目立つ偏りとした）。", ""]
    for c in r["clusters"]:
        top = sorted(c["z"].items(), key=lambda kv: -abs(kv[1]))[:5]
        lines += [f"## 系統{c['id'] + 1}：{c['name']}（{c['size']}件）", "",
                  "- 目立つ偏り：" + "、".join(f"{LABELS_JA.get(f, f)} {v:+.2f}" for f, v in top),
                  "- カテゴリ：" + "、".join(f"{k} {v}" for k, v in c["categories"].items()),
                  "- 中央値：" + "、".join(f"{LABELS_JA.get(f, f)} {fmt(v)}" for f, v in c["medians"].items()),
                  "- 代表サイト（中心に近い順）：", *[f"  - {u}" for u in c["representatives"]], ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--export", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("out/systematize"))
    args = ap.parse_args(argv)
    df = load(args.export)
    args.out.mkdir(parents=True, exist_ok=True)
    g = guidelines(df)
    (args.out / "guidelines.json").write_text(json.dumps(g, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "guidelines.md").write_text(guidelines_md(g), encoding="utf-8")
    r = clusters(df)
    (args.out / "clusters.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "clusters.md").write_text(clusters_md(r), encoding="utf-8")
    t = taste_axes(df)
    (args.out / "tastes.json").write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "tastes.md").write_text(taste_md(t), encoding="utf-8")
    print(f"目安: {args.out / 'guidelines.md'} / 系統: k={r['k']} → {args.out / 'clusters.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
