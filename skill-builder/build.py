"""体系化の結果からスキルの references を作り直す。

    uv run python -m analysis.systematize --export data/export_X.json --out out/systematize
    uv run python skill-builder/build.py --from out/systematize

SKILL.md と assets/tokens.css は人が書く（数値を変えたら、ここで出した numbers.md と見比べて直す）。
references/numbers.md・tastes.md・guidelines.json はデータから機械的に作る。
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import date
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skill" / "web-design-jp"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from", dest="src", type=Path, default=Path("out/systematize"))
    args = ap.parse_args(argv)
    ref = SKILL / "references"
    ref.mkdir(parents=True, exist_ok=True)
    g = json.loads((args.src / "guidelines.json").read_text(encoding="utf-8"))
    n = {vp: (v["n_excellent"], v["n_ordinary"]) for vp, v in g["viewports"].items()}
    head = (f"<!-- skill-builder/build.py が {date.today()} に作成。手で直さない -->\n\n"
            f"計測データ：優れたサイト {n.get('desktop', ('?',))[0]} 件・普通のサイト {n.get('desktop', ('?', '?'))[1]} 件（desktop）。\n\n")
    (ref / "numbers.md").write_text(head + (args.src / "guidelines.md").read_text(encoding="utf-8"), encoding="utf-8")
    (ref / "tastes.md").write_text(head + (args.src / "tastes.md").read_text(encoding="utf-8"), encoding="utf-8")
    shutil.copy(args.src / "guidelines.json", ref / "guidelines.json")
    print(f"更新: {ref}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
