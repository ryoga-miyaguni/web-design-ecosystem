"""MVPの分析：優れたサイトと普通のサイトで、20特徴量に差があるかを確かめる。

手順（設計ドキュメントの決定事項どおり）
  1. 特徴ごとに Mann-Whitney の U 検定と効果量（Cliff's delta）を出す。p値は Benjamini-Hochberg で補正
  2. ロジスティック回帰（標準化＋L2正則化）で、特徴の組み合わせで群を分けられるかを交差検証のAUCで見る
  3. 効果量が中程度以上（|delta| >= 0.33）の特徴が5個以上あれば「体系化へ進む」と判定する

入力は2通り:
    uv run python -m analysis.mvp_analysis --from-supabase
    uv run python -m analysis.mvp_analysis --json-dir out/json --labels data/labels.csv
      labels.csv は url,label（excellent / ordinary）の2列。intermediate は分析から外す

出力: --out（既定 out/analysis/）に report.md、feature_tests.csv、logistic_coefficients.csv
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, cross_val_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = [
    "body_font_size_px", "body_line_height_ratio", "body_letter_spacing_em", "heading_to_body_ratio",
    "font_size_levels", "font_family_count", "body_chars_per_line",
    "color_count_95", "bg_lightness", "mean_saturation", "accent_area_ratio", "body_contrast_ratio",
    "fv_whitespace_ratio", "content_max_width_px", "section_count", "section_space_mean_px",
    "section_space_std_px", "center_align_ratio", "image_area_ratio",
    "radius_distinct_count", "radius_mode_px", "motion_element_count", "transition_element_ratio",
]
# 角丸の最頻値は「丸ボタン型 = 9999」を含むカテゴリ寄りの値なので、検定では丸ボタン型かどうかに置き換える
DERIVED = {"radius_mode_px": ("radius_mode_is_pill", lambda s: (s == 9999).astype(float))}
MEDIUM_EFFECT = 0.33  # Cliff's delta の「中程度」（Romano ら 2006）
PROCEED_MIN_FEATURES = 5


# ---------------------------------------------------------------- 読み込み
def load_from_json(json_dir: Path, labels_csv: Path) -> pd.DataFrame:
    labels = pd.read_csv(labels_csv)
    rows = []
    for p in sorted(json_dir.glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        if r.get("status") != "ok":
            continue
        feats = {k: v for k, v in r["features"].items() if not k.startswith("_")}
        rows.append({"url": r["url"], "viewport": r["viewport"], **feats})
    df = pd.DataFrame(rows)
    return df.merge(labels[["url", "label"]], on="url", how="inner")


def load_from_export(path: Path) -> pd.DataFrame:
    """Supabase から書き出した JSON（site_id, url, label, viewport, status, features, measured_at の配列）を読む。

    書き出しには README の「分析用の書き出し」の SQL を使う。最新の計測が失敗のサイトは除く。
    """
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    meas = pd.DataFrame(rows).sort_values("measured_at", ascending=False)
    meas = meas.drop_duplicates(["site_id", "viewport"], keep="first")
    meas = meas[meas["status"] == "ok"].reset_index(drop=True)
    feats = pd.json_normalize(meas["features"].tolist())
    feats.columns = [c.replace("_meta.", "meta_") for c in feats.columns]
    return pd.concat([meas[["site_id", "url", "label", "viewport"]], feats], axis=1)


def load_from_supabase() -> pd.DataFrame:
    from dotenv import load_dotenv
    from supabase import create_client

    load_dotenv()
    db = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    scores = pd.DataFrame(db.table("site_scores").select("site_id,url,label").execute().data)
    meas = pd.DataFrame(
        db.table("measurements")
        .select("site_id,viewport,status,features,measured_at")
        .order("measured_at", desc=True)
        .execute()
        .data
    )
    if meas.empty:
        raise SystemExit("measurements に計測結果がありません")
    # サイト×画面幅ごとに最新の計測だけを使う。最新が失敗（ボット確認ページなど）なら、古い成功結果には戻らず除外する
    meas = meas.drop_duplicates(["site_id", "viewport"], keep="first")
    meas = meas[meas["status"] == "ok"].reset_index(drop=True)
    feats = pd.json_normalize(meas["features"].tolist())
    feats = feats[[c for c in feats.columns if not c.startswith("_")]]
    meas = pd.concat([meas[["site_id", "viewport"]].reset_index(drop=True), feats], axis=1)
    return meas.merge(scores, on="site_id")


# ---------------------------------------------------------------- 品質チェック
# 正しく測れていない計測を分析から外す（2026-12-20 の MVP 計測で見つかったもの）
ERROR_TITLE = re.compile(
    r"^(403|404|500|502|503)\b|forbidden|not found|^sorry$|リニューアルのお知らせ|ページが見つかりません|"
    r"お探しのページ|サイト移転|閉鎖|公開を終了|終了しました|request could not be satisfied|少々お待ちください|"
    r"サーバー初期ページ|^保護中",
    re.I,
)


def quality_filter(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(残す行, 外した行と理由)。_meta 列（meta_title, meta_page_height, meta_viewport_height）があるときだけ判定する。"""
    reasons = pd.Series("", index=df.index)
    if "meta_title" in df.columns:
        err = df["meta_title"].fillna("").str.strip().apply(lambda t: bool(ERROR_TITLE.search(t)))
        reasons[err] = "エラーページ（閉鎖・移転など）"
    if {"meta_page_height", "meta_viewport_height"} <= set(df.columns):
        # ページの高さが画面1枚分しかない：内側の箱がスクロールする作りで、最初の画面しか測れていない
        one = (df["meta_page_height"] <= df["meta_viewport_height"] + 10) & (reasons == "")
        reasons[one] = "1画面分しか測れていない（内側の箱がスクロールする作り）"
    dropped = df[reasons != ""].assign(reason=reasons[reasons != ""])
    return df[reasons == ""], dropped


# ---------------------------------------------------------------- 統計
def cliffs_delta(x: np.ndarray, y: np.ndarray) -> float:
    """P(x > y) - P(x < y)。x が優れた群。正なら優れた群のほうが大きい。"""
    x = np.asarray(x)[:, None]
    y = np.asarray(y)[None, :]
    return float((x > y).mean() - (x < y).mean())


def bh_adjust(p: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg で補正した q 値。"""
    p = np.asarray(p, dtype=float)
    n = len(p)
    order = np.argsort(p)
    ranked = p[order] * n / np.arange(1, n + 1)
    q = np.minimum.accumulate(ranked[::-1])[::-1]
    out = np.empty(n)
    out[order] = np.clip(q, 0, 1)
    return out


def prepare(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    df = df[df["label"].isin(["excellent", "ordinary"])].copy()
    cols = []
    for f in FEATURES:
        if f not in df.columns:
            continue
        if f in DERIVED:
            name, fn = DERIVED[f]
            df[name] = fn(df[f])
            cols.append(name)
        else:
            df[f] = pd.to_numeric(df[f], errors="coerce")
            cols.append(f)
    return df, cols


def feature_tests(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    rows = []
    for c in cols:
        ex = df.loc[df.label == "excellent", c].dropna().to_numpy()
        od = df.loc[df.label == "ordinary", c].dropna().to_numpy()
        if len(ex) < 3 or len(od) < 3 or np.unique(np.r_[ex, od]).size < 2:
            rows.append({"feature": c, "n_excellent": len(ex), "n_ordinary": len(od)})
            continue
        p = mannwhitneyu(ex, od, alternative="two-sided").pvalue
        rows.append(
            {
                "feature": c,
                "n_excellent": len(ex),
                "n_ordinary": len(od),
                "median_excellent": float(np.median(ex)),
                "median_ordinary": float(np.median(od)),
                "excellent_p10": float(np.percentile(ex, 10)),
                "excellent_p90": float(np.percentile(ex, 90)),
                "cliffs_delta": cliffs_delta(ex, od),
                "p_value": p,
            }
        )
    out = pd.DataFrame(rows)
    mask = out["p_value"].notna()
    out.loc[mask, "q_value"] = bh_adjust(out.loc[mask, "p_value"].to_numpy())
    out["abs_delta"] = out["cliffs_delta"].abs()
    out["medium_or_larger"] = out["abs_delta"] >= MEDIUM_EFFECT
    return out.sort_values("abs_delta", ascending=False, na_position="last").reset_index(drop=True)


def logistic(df: pd.DataFrame, cols: list[str], seed: int = 0) -> tuple[float, float, pd.DataFrame]:
    usable = [c for c in cols if df[c].notna().mean() >= 0.5]  # 半分以上欠けている特徴は使わない
    X = df[usable].to_numpy(dtype=float)
    y = (df["label"] == "excellent").astype(int).to_numpy()
    model = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=1.0, max_iter=2000))
    n_splits = int(min(5, np.bincount(y).min()))
    if n_splits < 2:
        raise SystemExit("各群に2件以上のサイトが必要です")
    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    auc = cross_val_score(model, X, y, cv=cv, scoring="roc_auc")
    model.fit(X, y)
    coef = pd.DataFrame({"feature": usable, "coefficient": model[-1].coef_[0]})
    coef["abs"] = coef["coefficient"].abs()
    return float(auc.mean()), float(auc.std()), coef.sort_values("abs", ascending=False).drop(columns="abs")


# ---------------------------------------------------------------- レポート
def fmt(v, d=3):
    return "" if pd.isna(v) else f"{v:.{d}g}" if isinstance(v, float) else str(v)


def write_report(out_dir: Path, by_vp: dict, dropped: pd.DataFrame | None = None, era: list[str] | None = None) -> str:
    lines = ["# MVP分析レポート", ""] + (era or [])
    if dropped is not None and not dropped.empty:
        lines += ["## 分析から外した計測", "", "| 画面幅 | ラベル | 理由 | 件数 |", "| --- | --- | --- | --- |"]
        for (vp, lab, why), n in dropped.groupby(["viewport", "label", "reason"]).size().items():
            lines.append(f"| {vp} | {lab} | {why} | {n} |")
        lines += ["", "一覧は excluded.csv。", ""]
    for vp, (tests, auc, auc_sd, coef, n_ex, n_od) in by_vp.items():
        n_medium = int(tests["medium_or_larger"].sum())
        go = n_medium >= PROCEED_MIN_FEATURES
        lines += [
            f"## {vp}",
            "",
            f"- サイト数：優れた {n_ex} 件、普通 {n_od} 件",
            f"- 効果量が中程度以上（|Cliff's delta| ≥ {MEDIUM_EFFECT}）の特徴：**{n_medium} 個**",
            f"- ロジスティック回帰の交差検証AUC：**{auc:.3f}**（±{auc_sd:.3f}）",
            f"- 判定：**{'体系化へ進む' if go else '特徴量や収集方法を見直す'}**（基準：{PROCEED_MIN_FEATURES} 個以上）",
            "",
            "| 特徴量 | 優れた群の中央値 | 普通の群の中央値 | 優れた群の10〜90% | Cliff's delta | q値 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for _, r in tests.iterrows():
            band = "" if pd.isna(r.get("excellent_p10")) else f"{fmt(r['excellent_p10'])}〜{fmt(r['excellent_p90'])}"
            lines.append(
                f"| {r['feature']} | {fmt(r.get('median_excellent'))} | {fmt(r.get('median_ordinary'))} | {band} "
                f"| {fmt(r.get('cliffs_delta'), 2)} | {fmt(r.get('q_value'), 2)} |"
            )
        lines += ["", "ロジスティック回帰の係数（標準化後。正なら優れた群に寄る）：", ""]
        lines += [f"- {r.feature}: {r.coefficient:+.2f}" for r in coef.head(10).itertuples()]
        lines.append("")
    text = "\n".join(lines)
    (out_dir / "report.md").write_text(text, encoding="utf-8")
    return text


def era_table(df: pd.DataFrame) -> list[str]:
    """制作時期の手がかりを、ラベル別に比べる表（desktop の計測を使う）。"""
    if "meta_copyright_year" not in df.columns:
        return []
    d = df[df["viewport"] == "desktop"] if "viewport" in df.columns else df
    lines = ["## 制作時期の手がかり（desktop）", "",
             "| ラベル | 著作権表記の年（中央値） | 2023年以降の割合 | 表記なし | 新しめの技術スコア（0〜4、平均） |",
             "| --- | --- | --- | --- | --- |"]
    for lab, g in d.groupby("label"):
        y = pd.to_numeric(g["meta_copyright_year"], errors="coerce")
        tech = pd.to_numeric(g.get("meta_modern_tech_score"), errors="coerce") if "meta_modern_tech_score" in g else pd.Series(dtype=float)
        lines.append(
            f"| {lab} | {'' if pd.isna(y.median()) else int(y.median())} | {fmt((y >= 2023).sum() / max(1, y.notna().sum()), 2)} | {int(y.isna().sum())} 件 "
            f"| {fmt(tech.mean(), 2) if len(tech) else ''} |"
        )
    return lines + [""]


def run(df: pd.DataFrame, out_dir: Path, recent_since: int | None = None, min_tech: int | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    df, dropped = quality_filter(df)
    era = era_table(df)
    if min_tech is not None:
        # 「どちらも今どきの作り」のサイトどうしで比べ、制作時期・制作体制の違いで差が出ていないかを確かめる
        t = pd.to_numeric(df.get("meta_modern_tech_score"), errors="coerce")
        df = df[t >= min_tech]
        era += [f"**新しめの技術スコアが {min_tech} 以上のサイトだけで分析している。**", ""]
    if recent_since is not None:
        # 制作時期の違いで差が出ていないかを確かめるため、両方の群を「最近のサイト」に絞る
        y = pd.to_numeric(df.get("meta_copyright_year"), errors="coerce")
        df = df[y >= recent_since]
        era += [f"**著作権表記が {recent_since} 年以降のサイトだけで分析している。**（表記の無いサイトは除外）", ""]
    if not dropped.empty:
        cols_keep = [c for c in ["viewport", "label", "url", "meta_title", "reason"] if c in dropped.columns]
        dropped[cols_keep].to_csv(out_dir / "excluded.csv", index=False)
    df, cols = prepare(df)
    results = {}
    for vp, part in df.groupby("viewport"):
        tests = feature_tests(part, cols)
        auc, sd, coef = logistic(part, cols)
        tests.to_csv(out_dir / f"feature_tests_{vp}.csv", index=False)
        coef.to_csv(out_dir / f"logistic_coefficients_{vp}.csv", index=False)
        results[vp] = (tests, auc, sd, coef, int((part.label == "excellent").sum()), int((part.label == "ordinary").sum()))
    write_report(out_dir, results, dropped, era)
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MVPの群間比較を実行する")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-supabase", action="store_true")
    src.add_argument("--json-dir", type=Path)
    src.add_argument("--export", type=Path, help="Supabase から書き出した計測結果の JSON")
    ap.add_argument("--labels", type=Path, help="--json-dir のときに使う url,label のCSV")
    ap.add_argument("--out", type=Path, default=Path("out/analysis"))
    ap.add_argument("--recent-since", type=int, help="著作権表記がこの年以降のサイトだけで分析する（制作時期の影響の確認用）")
    ap.add_argument("--min-tech", type=int, help="新しめの技術スコア（0〜4）がこの値以上のサイトだけで分析する（制作時期・制作体制の影響の確認用）")
    args = ap.parse_args(argv)

    if args.from_supabase:
        df = load_from_supabase()
    elif args.export:
        df = load_from_export(args.export)
    else:
        if not args.labels:
            ap.error("--json-dir には --labels も指定してください")
        df = load_from_json(args.json_dir, args.labels)
    run(df, args.out, recent_since=args.recent_since, min_tech=args.min_tech)
    print((args.out / "report.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
