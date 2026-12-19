"""合成データで分析の流れを確かめる：差を仕込んだ特徴だけが効果量の上位に来るか。"""

import numpy as np
import pandas as pd

from analysis.mvp_analysis import FEATURES, bh_adjust, cliffs_delta, run


def synthetic(n=120, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for label in ("excellent", "ordinary"):
        ex = label == "excellent"
        for i in range(n):
            f = {k: rng.normal(0, 1) for k in FEATURES}
            # 差を仕込む特徴（優れた群で行間が広く、色数とフォント数が少ない）
            f["body_line_height_ratio"] = rng.normal(1.85 if ex else 1.6, 0.12)
            f["color_count_95"] = rng.poisson(8 if ex else 18)
            f["font_family_count"] = rng.integers(1, 3) if ex else rng.integers(2, 5)
            f["fv_whitespace_ratio"] = rng.normal(0.6 if ex else 0.45, 0.1)
            f["section_space_std_px"] = rng.normal(15 if ex else 40, 10)
            f["radius_mode_px"] = rng.choice([8, 9999])
            for vp in ("desktop", "mobile"):
                rows.append({"url": f"https://{label}{i}.jp/", "viewport": vp, "label": label, **f})
    return pd.DataFrame(rows)


def test_cliffs_delta_and_bh():
    assert cliffs_delta(np.array([3, 4]), np.array([1, 2])) == 1.0
    assert cliffs_delta(np.array([1, 2]), np.array([1, 2])) == 0.0
    q = bh_adjust(np.array([0.01, 0.04, 0.03, 0.5]))
    assert np.all(q >= np.array([0.01, 0.04, 0.03, 0.5]) - 1e-12) and q.max() <= 1


def test_planted_differences_are_found(tmp_path):
    res = run(synthetic(), tmp_path)
    tests, auc, _, _, n_ex, n_od = res["desktop"]
    assert (n_ex, n_od) == (120, 120)
    top5 = set(tests.head(5)["feature"])
    assert top5 == {"body_line_height_ratio", "color_count_95", "font_family_count", "fv_whitespace_ratio", "section_space_std_px"}
    assert tests["medium_or_larger"].sum() == 5
    assert auc > 0.9
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "体系化へ進む" in report
