# Web Design Ecosystem

優れた日本語Webサイト（LP・コーポレート）のトップページを計測し、デザインの特徴をデータで体系化して、Webデザインを出力するスキルを生成・評価するためのリポジトリ。

```
① 収集 → ② 特徴抽出 → ③ 分析・体系化 → ④ スキル生成 → ⑤ 評価
   ↑                                                   │
   └──────────── 定期的に再収集・スキルを更新 ←──────────┘
```

## フォルダ構成

| フォルダ | 役割 | 状態 |
| --- | --- | --- |
| `supabase/migrations/` | データベース定義 | 作成済み |
| `collector/` | 出典ごとの掲載リスト（CSV）を取り込む | 作成済み（CSV取り込み） |
| `extractor/` | トップページを開いて20特徴量を計測する | 作成済み |
| `analysis/` | 群間差の検定と要因分析（`mvp_analysis.py`） | 作成済み |
| `skill-builder/` | 分析結果から `skill/references/` を生成する | 未着手 |
| `eval/` | スキルの出力を評価する | 未着手 |
| `skill/` | 生成されるスキル本体。**他のフォルダを参照しない**（後で別リポジトリに切り出せるように） | 未着手 |
| `tests/` | テスト用ページと計測のテスト | 作成済み |

スクリーンショットと計測データは git に入れず、Supabase に置く。

## セットアップ

```bash
uv sync                          # 依存関係をインストール
uv run playwright install chromium   # Chrome が手元にあれば不要（CHROME_PATH で指定）
cp .env.example .env             # Supabase の URL と service_role キーを書く
```

Supabase 側は、ダッシュボードの SQL Editor で `supabase/migrations/20261219000000_init.sql` を実行するか、Supabase CLI で `supabase db push` する。

## GitHub Actions で計測する（おすすめ）

手元に環境を作らなくても、GitHub Actions で取り込みから計測・保存まで実行できる。

1. Settings > Secrets and variables > Actions に `SUPABASE_SERVICE_ROLE_KEY` を登録する。値は Supabase の Settings > API Keys >「Publishable and secret API keys」タブの Secret key（`sb_secret_...`）。変数名は互換のため service_role のまま
2. Actions タブ > **measure** > Run workflow で、掲載リストのCSV（既定は `collector/lists/pilot.csv`）を指定して実行する
3. 結果は Supabase の `measurements` テーブルと `screenshots` バケットに入る。実行ごとの `out/` も成果物として14日間残る

Supabase プロジェクト：`web-design-ecosystem`（`https://cynsbfeherniqllhnuko.supabase.co`、東京リージョン）

テストは push のたびに **test** ワークフローで自動実行される。

## 優れたサイトの収集（手元のPCで実行）

4つのギャラリー（MUUUUU.ORG、S5-Style、I/O 3000、SANKOU!）から掲載サイトを集め、2か所以上に載ったサイトを「優れた」候補として書き出す。データセンターからだとブロックされやすいので、手元のPCで実行する。

```bash
uv sync
uv run python -m collector.galleries --max-pages 5   # まずお試し（数分）
uv run python -m collector.galleries                 # 本番（各カテゴリ最大30ページ。1〜2時間）
```

- 出力は `collector/lists/galleries/` に `excellent.csv`（2か所以上）、`intermediate.csv`（1か所のみ）、`listings_raw.csv`（確認用）
- 各ギャラリーの robots.txt に従い、リクエストの間隔は3秒（`--delay`）。取得したHTMLは `.cache/galleries/` に残り、途中で止めても続きから再開できる
- 計測するのはギャラリーが紹介したページそのもの。コーポレートならトップページ、LPならそのページ（URLのパスは残し、クエリは落とす）
- カテゴリはギャラリー側の分類から決め、無ければURL（トップページならコーポレート）とタイトル（イベント系の語）から推定する。根拠は `category_basis` 列に入る（`gallery` / `title` / `url`）

終わったら `excellent.csv` を push し、Actions の **measure** で `collector/lists/galleries/excellent.csv` を指定して実行する。

## 普通のサイトの収集とMVP用リスト（手元のPCで実行）

普通のサイトは、Common Crawl（公開されているWebの巡回データ）のURL索引から無作為に選ぶ。検索APIは、Googleが新規受付を終了し、Braveも無料プランを廃止したため使わない。

```bash
uv run python -m collector.ordinary      # 目標：corporate 100 / lp_service 40 / lp_store 50 / lp_event 10（--quota で変更）
uv run python -m collector.build_mvp     # 優れたサイトから同じ目標数を選び、collector/lists/mvp.csv を作る
```

- コーポレートは `*.co.jp` のトップページ、LPは `/lp/` `/campaign/` などを含むページ、店舗はホスト名に cafe / hotel / salon などを含むトップページ、イベントはURLに fes / event などを含むページから候補を取り、ページのタイトルで確かめる
- 日本語でないページ、売り出し中のドメイン、ポータル・SNS・官公庁・学校、ギャラリーに載っているサイトは除く
- 索引は Common Crawl の配布用サーバー（data.commoncrawl.org）から直接読む。検索用サーバー（index.commoncrawl.org）は混雑で止まりやすいため使わない。初回だけ索引の目次（cluster.idx、100MB前後）を読み、`.jp` の部分を `.cache/commoncrawl/` に残す
- 候補ページは1回だけ取得し、robots.txt に従う。乱数の種（`--seed`）を固定しているので、同じ条件で選び直せる
- 店舗とイベントはURLの語で候補を絞っているため、名前に業種を含むサイトに少し偏る

`mvp.csv` を push し、Actions の **measure** で `collector/lists/mvp.csv` を指定して実行する。

## 使い方（手元で動かす場合）

### 1. 掲載リストを取り込む

`collector/templates/listings_template.csv` と同じ列でCSVを作り、取り込む。リポジトリに置くリストは `collector/lists/` に入れる（`pilot.csv` は試験用の5サイト）。

```bash
uv run python -m collector.import_listings data/listings.csv --dry-run   # 検証だけ
uv run python -m collector.import_listings data/listings.csv
```

- `source_name` は `sources` テーブルの名前と同じ表記にする。検索で見つけたサイトは `ジャンル検索`
- `category` は `lp_event` / `lp_store` / `lp_service` / `corporate`
- URLはトップページに正規化される（パスやクエリは落とす）

### 2. 計測する

```bash
uv run python -m extractor.measure --csv data/listings.csv --out out/            # 手元に保存
uv run python -m extractor.measure --csv data/listings.csv --out out/ --upload   # Supabase にも保存
```

- 幅1440px（desktop）と390px（mobile）でトップページを開き、最後までスクロールしてから計測する
- ページを開く間隔は既定で3秒（`--delay`）
- 出力：`out/json/<ドメイン>_<viewport>.json` と `out/screenshots/<ドメイン>_<viewport>.png`（ページ全体、高さ上限20000px）

### 3. ラベルを見る

`site_scores` ビューが出典からスコアとラベルを都度計算する。

| スコア | ラベル | 意味 |
| --- | --- | --- |
| 2以上 | `excellent` | 審査型アワード受賞、またはギャラリー2つ以上に掲載 |
| 1 | `intermediate` | ギャラリー1つだけに掲載。MVPの分析からは外す |
| 0 | `ordinary` | 検索でのみ見つかったサイト |

## 計測する特徴量

| # | キー | 内容 | 計測元 |
| --- | --- | --- | --- |
| 1 | `body_font_size_px` | 本文の文字サイズ（文字数で重み付けした最頻値） | DOM |
| 2 | `body_line_height_ratio` | 本文の行間（line-height ÷ font-size。`normal` は1.2とみなす） | DOM |
| 3 | `body_letter_spacing_em` | 本文の字間（em） | DOM |
| 4 | `heading_to_body_ratio` | 最大の文字サイズ ÷ 本文の文字サイズ | DOM |
| 5 | `font_size_levels` | 文字サイズの段階数（全文字の1%以上を占めるもの） | DOM |
| 6 | `font_family_count` | フォントファミリー数（指定の先頭。全文字の1%以上） | DOM |
| 7 | `body_chars_per_line` | 本文1行の文字数（2行以上ある本文要素の内容幅 ÷ 文字サイズ） | DOM |
| 8 | `color_count_95` | 面積の95%を占めるのに必要な色の数（RGB各16段階に量子化） | 画像 |
| 9 | `bg_lightness` | 最大面積の色の明度（HSLのL、0〜1） | 画像 |
| 10 | `mean_saturation` | 主要色の彩度の面積加重平均（HSVのS、0〜1） | 画像 |
| 11 | `accent_area_ratio` | 鮮やかな画素（S>0.5 かつ V>0.35）の面積比 | 画像 |
| 12 | `body_contrast_ratio` | 本文の文字色と背景色のコントラスト比（WCAG。背景が画像の要素は除外） | DOM |
| 13 | `fv_whitespace_ratio` | 最初の画面で、文字にも画像にも覆われていない面積の割合 | DOM |
| 14 | `content_max_width_px` | 文字要素の幅の90パーセンタイル | DOM |
| 15 | `section_count` | セクション数 | DOM |
| 16 | `section_space_mean_px` / `section_space_std_px` | セクション内の上下余白の平均と標準偏差 | DOM |
| 17 | `center_align_ratio` | 中央揃えの文字の割合 | DOM |
| 18 | `image_area_ratio` | 画像・動画・背景画像・大きめのSVGの面積比 | DOM |
| 19 | `radius_distinct_count` / `radius_mode_px` | 角丸の種類数と最頻値（丸ボタン型は9999） | DOM |
| 20 | `motion_element_count` | キーフレームアニメーションが設定されたまとまりの数 | DOM |
| 補助 | `transition_element_ratio` | transition が設定されたブロックの割合（制作ツールが既定で付けることがあるので参考値） | DOM |

`_meta` にはページの高さ、文字数、要素数など、品質確認用の補助情報が入る。

### 計測の限界（分析時に注意）

- フォントは CSS 指定の先頭を見ている。実際に描画されたフォント（Webフォントの読み込み失敗など）とはずれることがある
- セクションは「ラッパーを下りて最初に枝分かれした階層の、高さ80px以上の子」と推定している。セクションの区切りが無い平坦なページでは1になり、余白の値が `null` になる
- 色の特徴は写真の多いページで値が大きくなる。`image_area_ratio` と合わせて解釈する
- 計測後に表示が変わるページ（カルーセルなど）は、計測した瞬間の状態になる
- 文字は「最も近いブロック要素」ごとにまとめて数える。1文字ずつ span で包むアニメーションでも段落として扱える
- 本文は「20文字以上のまとまり」の中で最も多い文字サイズ。短い見出しやラベルが大量にあるページでも文章を拾う。縦書きは高さを行の長さとして扱う
- 角丸は短辺12px未満の点や飾りを数えない

## テスト

```bash
CHROME_PATH=/usr/bin/google-chrome uv run pytest
```

`tests/fixtures/` の「整ったページ」と「雑然としたページ」を file:// で開き、特徴量が期待どおりの向きに出るかを確かめる。ネットワークは使わない。

## MVPの分析

```bash
uv run --group analysis python -m analysis.mvp_analysis --from-supabase
uv run --group analysis python -m analysis.mvp_analysis --json-dir out/json --labels data/labels.csv
```

画面幅ごとに、特徴量ごとの Mann-Whitney の U 検定と効果量（Cliff's delta、q値はBenjamini-Hochberg補正）、ロジスティック回帰の交差検証AUCを出す。効果量が中程度以上（|delta| ≥ 0.33）の特徴が5個以上あれば「体系化へ進む」と判定する。結果は `out/analysis/report.md` に出る。

## スキルと評価

- `skill/web-design-jp/`：スキル本体。`SKILL.md` と `assets/tokens.css` は人が書き、`references/` はデータから作る
- 体系化 → スキルの references を作り直す：

      uv run python -m analysis.systematize --export data/export_X.json --out out/systematize
      uv run python skill-builder/build.py --from out/systematize

- スキルで作ったページを評価する（優れたサイトと同じ計測をして、目安の範囲と「優れたサイトらしさ」で採点）：

      uv run python eval/evaluate.py eval/samples/*.html --export data/export_X.json --out out/eval
