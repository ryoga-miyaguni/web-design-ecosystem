"""スクリーンショットから色の特徴量（#8〜#11）を計測する。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

# 縮小後の幅。色の面積比を見るだけなので、細部は要らない
ANALYSIS_WIDTH = 360
# RGB 各チャンネルを 4bit（16段階）に量子化して色を数える
BITS = 4


def _rgb_to_hsv(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """0〜1 の RGB 配列（N×3）から、彩度 S と明度 V を返す。"""
    mx = rgb.max(axis=1)
    mn = rgb.min(axis=1)
    s = np.where(mx > 0, (mx - mn) / np.where(mx > 0, mx, 1), 0.0)
    return s, mx


def color_features(screenshot: Path | str) -> dict:
    img = Image.open(screenshot).convert("RGB")
    if img.width > ANALYSIS_WIDTH:
        h = max(1, round(img.height * ANALYSIS_WIDTH / img.width))
        img = img.resize((ANALYSIS_WIDTH, h), Image.Resampling.BOX)
    px = np.asarray(img, dtype=np.uint8).reshape(-1, 3)

    # ---- 量子化して色ごとの面積を数える ----
    shift = 8 - BITS
    q = (px >> shift).astype(np.int32)
    keys = (q[:, 0] << (2 * BITS)) | (q[:, 1] << BITS) | q[:, 2]
    counts = np.bincount(keys, minlength=1 << (3 * BITS))
    order = np.argsort(counts)[::-1]
    share = counts[order] / counts.sum()
    cum = np.cumsum(share)
    # #8 主要色数：面積の95%に達するまでに必要な色の数
    n95 = int(np.searchsorted(cum, 0.95) + 1)

    top = order[:n95]
    # 各色の代表値は、量子化の中心ではなくその色に入った画素の平均色を使う（白と生成りを区別するため）
    nbins = 1 << (3 * BITS)
    sums = np.stack([np.bincount(keys, weights=px[:, c].astype(np.float64), minlength=nbins) for c in range(3)], axis=1)
    centers = sums[top] / counts[top, None] / 255.0  # 0〜1
    top_w = counts[top].astype(np.float64)

    # #9 背景の明度：最も面積の大きい色の明度（HSL の L）
    c0 = centers[0]
    bg_lightness = float((c0.max() + c0.min()) / 2)

    # #10 平均彩度：主要色の彩度を面積で重み付け平均（HSV の S）
    s_top, _ = _rgb_to_hsv(centers)
    mean_saturation = float(np.average(s_top, weights=top_w))

    # #11 アクセント色の面積比：鮮やかな画素（S>0.5 かつ V>0.35）の割合
    s_all, v_all = _rgb_to_hsv(px.astype(np.float64) / 255.0)
    accent_ratio = float(np.mean((s_all > 0.5) & (v_all > 0.35)))

    return {
        "color_count_95": n95,
        "bg_lightness": round(bg_lightness, 3),
        "mean_saturation": round(mean_saturation, 3),
        "accent_area_ratio": round(accent_ratio, 3),
    }
