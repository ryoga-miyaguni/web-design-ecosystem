# 比較：baseline（なし） vs skill_v1（あり）

範囲内＝スキルの指示に対応する特徴のうち、優れたサイトの25〜75%点に入った数。確率＝優れたサイトらしさ。

| ページ | 画面 | 範囲内（なし→あり） | 最低線（なし→あり） | 確率（なし→あり） |
| --- | --- | --- | --- | --- |
| corporate | desktop | 4/7 → 5/7 | OK → OK | 79% → 60% |
| corporate | mobile | 4/7 → 5/7 | OK → OK | 79% → 74% |
| lp-event | desktop | 5/7 → 4/7 | OK → OK | 84% → 83% |
| lp-event | mobile | 5/7 → 4/7 | OK → OK | 59% → 78% |
| lp-service | desktop | 5/7 → 4/7 | OK → OK | 40% → 80% |
| lp-service | mobile | 5/7 → 5/7 | OK → OK | 47% → 76% |
| lp-store | desktop | 4/7 → 6/7 | OK → OK | 43% → 69% |
| lp-store | mobile | 2/7 → 6/7 | OK → OK | 41% → 64% |

- 確率の平均：59% → 73%
- 範囲内の合計：34 → 39（8 ページ×画面）