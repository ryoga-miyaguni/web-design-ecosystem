-- Webデザイン体系化エコシステム：初期スキーマ
-- 収集（sites, sources, source_listings）→ 計測（measurements）→ 評価（evaluations）
-- 書き込み・読み出しはすべて手元のスクリプトから service_role キーで行う前提。
-- そのため RLS を有効にしたうえでポリシーは作らず、anon / authenticated からは何も見えないようにする。

-- =========================================================
-- sources：出典（アワード、ギャラリー、検索）
-- =========================================================
create table public.sources (
  id          bigint generated always as identity primary key,
  name        text not null unique,
  kind        text not null check (kind in ('award', 'gallery', 'search')),
  -- 「優れた」スコアへの加点。award=3, gallery=1, search=0
  weight      smallint not null check (weight >= 0),
  url         text,
  note        text,
  created_at  timestamptz not null default now()
);

comment on column public.sources.weight is 'site_scores でのスコア加点。award=3, gallery=1, search=0';

insert into public.sources (name, kind, weight, url) values
  ('Studio Design Award',          'award',   3, null),
  ('Webグランプリ',                  'award',   3, 'https://award.wab.ne.jp/'),
  ('Awwwards',                     'award',   3, 'https://www.awwwards.com/'),
  ('CSS Design Awards',            'award',   3, 'https://www.cssdesignawards.com/'),
  ('S5-Style',                     'gallery', 1, 'https://s5-style.com/'),
  ('MUUUUU.ORG',                   'gallery', 1, 'https://muuuuu.org/'),
  ('I/O 3000',                     'gallery', 1, 'https://io3000.com/'),
  ('SANKOU!',                      'gallery', 1, 'https://sankoudesign.com/'),
  ('LPアーカイブ',                    'gallery', 1, null),
  ('イケてるランディングページデザイン集めました', 'gallery', 1, 'https://zero-s.jp/lp-med/'),
  ('ジャンル検索',                    'search',  0, null);

-- =========================================================
-- sites：計測対象のサイト（トップページのURL単位）
-- =========================================================
create table public.sites (
  id          bigint generated always as identity primary key,
  url         text not null unique,       -- 正規化済みのトップページURL（末尾スラッシュあり）
  domain      text not null,
  category    text not null check (category in ('lp_event', 'lp_store', 'lp_service', 'corporate')),
  title       text,
  is_active   boolean not null default true,   -- 閉鎖・リニューアルで対象外にしたら false
  created_at  timestamptz not null default now()
);

create index sites_category_idx on public.sites (category);

-- =========================================================
-- source_listings：どのサイトがどの出典に載っていたか
-- =========================================================
create table public.source_listings (
  site_id      bigint not null references public.sites (id) on delete cascade,
  source_id    bigint not null references public.sources (id) on delete restrict,
  listed_on    date,          -- 出典に掲載・受賞した日（分かれば）
  award_name   text,          -- 受賞名（Grand Prix など）
  listing_url  text,          -- 出典側の掲載ページURL
  search_query text,          -- 検索で拾った場合のクエリ
  search_rank  smallint check (search_rank between 1 and 100),
  created_at   timestamptz not null default now(),
  primary key (site_id, source_id)
);

-- 主キーは site_id 始まりなので、source_id 側の外部キーにも索引を張る
create index source_listings_source_id_idx on public.source_listings (source_id);

-- =========================================================
-- measurements：計測結果（サイト × 画面幅 × 計測日時）
-- 特徴量は増減するので jsonb にまとめる。分析時に pandas で展開する。
-- =========================================================
create table public.measurements (
  id                 bigint generated always as identity primary key,
  site_id            bigint not null references public.sites (id) on delete cascade,
  viewport           text not null check (viewport in ('desktop', 'mobile')),
  status             text not null check (status in ('ok', 'error')),
  error              text,
  extractor_version  text not null,
  features           jsonb,                 -- 20特徴量 + 補助的なメタ情報
  screenshot_path    text,                  -- Storage の screenshots バケット内のパス
  measured_at        timestamptz not null default now(),
  check ((status = 'ok') = (features is not null))
);

-- 「サイトごとの最新の計測」を引くための索引
create index measurements_site_viewport_time_idx
  on public.measurements (site_id, viewport, measured_at desc);

-- =========================================================
-- evaluations：スキル出力の評価結果
-- =========================================================
create table public.evaluations (
  id             bigint generated always as identity primary key,
  run_id         text not null,                 -- 1回の評価実行をまとめるID
  method         text not null check (method in ('quantitative', 'ai_pairwise', 'human_pairwise')),
  prompt_key     text not null,                 -- お題（event_lp, store_lp など）
  skill_version  text,                          -- 評価したスキルの版（git のタグやコミット）
  left_ref       text,                          -- 一対比較の左（生成物のパスや site_id）
  right_ref      text,
  winner         text check (winner in ('left', 'right', 'tie')),
  score          numeric,                       -- 定量評価のスコアなど
  detail         jsonb,                         -- ルーブリックごとの判定、理由など
  created_at     timestamptz not null default now(),
  check (method = 'quantitative' or winner is not null)
);

create index evaluations_run_id_idx on public.evaluations (run_id);

-- =========================================================
-- site_scores：出典からスコアとラベルを都度計算するビュー
--   score >= 3 → excellent（審査型アワード受賞、またはギャラリー3つ以上）
--   1 <= score < 3 → intermediate（ギャラリー1〜2つ。MVPの分析からは外す）
--   score = 0 → ordinary（検索でのみ見つかったサイト）
-- =========================================================
create view public.site_scores
with (security_invoker = true) as
select
  s.id as site_id,
  s.url,
  s.category,
  coalesce(sum(src.weight), 0)::int as score,
  count(*) filter (where src.kind = 'award')   as award_count,
  count(*) filter (where src.kind = 'gallery') as gallery_count,
  case
    when coalesce(sum(src.weight), 0) >= 3 then 'excellent'
    when coalesce(sum(src.weight), 0) >= 1 then 'intermediate'
    else 'ordinary'
  end as label
from public.sites s
left join public.source_listings sl on sl.site_id = s.id
left join public.sources src on src.id = sl.source_id
where s.is_active
group by s.id, s.url, s.category;

-- =========================================================
-- RLS：ポリシーなしで有効化（service_role だけが読み書きできる）
-- =========================================================
alter table public.sources          enable row level security;
alter table public.sites            enable row level security;
alter table public.source_listings  enable row level security;
alter table public.measurements     enable row level security;
alter table public.evaluations      enable row level security;

-- =========================================================
-- Storage：スクリーンショット用の非公開バケット
-- =========================================================
insert into storage.buckets (id, name, public)
values ('screenshots', 'screenshots', false)
on conflict (id) do nothing;
