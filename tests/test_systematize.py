import numpy as np
import pandas as pd

from analysis.systematize import guidelines, taste_axes


def fake(n=40, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for label, shift in [("excellent", 1.0), ("ordinary", 0.0)]:
        for i in range(n):
            for vp in ["desktop", "mobile"]:
                rows.append({
                    "url": f"https://{label}{i}.jp/", "label": label, "viewport": vp,
                    "category": "corporate" if i % 2 else "lp_store",
                    "heading_to_body_ratio": 2 + 3 * shift + rng.normal(0, .5),
                    "section_space_mean_px": 40 + 40 * shift + rng.normal(0, 5),
                    "mean_saturation": rng.uniform(0, .3), "accent_area_ratio": rng.uniform(0, .2),
                    "color_count_95": rng.integers(20, 200), "motion_element_count": rng.integers(0, 10),
                    "font_family_count": rng.integers(1, 4), "body_font_size_px": 15 + rng.normal(0, 1),
                })
    return pd.DataFrame(rows)


def test_guidelines_marks_key_features():
    g = guidelines(fake())
    f = g["viewports"]["desktop"]["features"]
    assert f["heading_to_body_ratio"]["key"] and f["section_space_mean_px"]["key"]
    assert not f["body_font_size_px"]["key"]
    e = f["heading_to_body_ratio"]["excellent"]
    assert e["p25"] < e["p50"] < e["p75"]
    assert set(f["heading_to_body_ratio"]["by_category"]) == {"corporate", "lp_store"}


def test_taste_axes_split_into_four():
    t = taste_axes(fake())
    assert [q["id"] for q in t["quadrants"]] == ["quiet_mono", "bold_mono", "quiet_color", "bold_color"]
    assert sum(q["size"] for q in t["quadrants"]) == 40
    assert all(len(q["representatives"]) > 0 for q in t["quadrants"])
