# 比較：baseline（なし） vs skill（あり）

範囲内＝スキルの指示に対応する特徴のうち、優れたサイトの25〜75%点に入った数。確率＝優れたサイトらしさ。

| ページ | 画面 | 範囲内（なし→あり） | 最低線（なし→あり） | 確率（なし→あり） |
| --- | --- | --- | --- | --- |
| corporate | desktop | 4/7 → 5/7 | OK → OK | 79% → 57% |
| corporate | mobile | 4/7 → 5/7 | OK → OK | 79% → 62% |
| lp-event | desktop | 5/7 → 7/7 | OK → OK | 84% → 75% |
| lp-event | mobile | 5/7 → 6/7 | OK → OK | 59% → 77% |
| lp-service | desktop | 5/7 → 7/7 | OK → OK | 40% → 86% |
| lp-service | mobile | 5/7 → 6/7 | OK → OK | 47% → 73% |
| lp-store | desktop | 4/7 → 4/7 | OK → OK | 43% → 59% |
| lp-store | mobile | 2/7 → 4/7 | OK → OK | 41% → 54% |

- 確率の平均：59% → 68%
- 範囲内の合計：34 → 44（8 ページ×画面）