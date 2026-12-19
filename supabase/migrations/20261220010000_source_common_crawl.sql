-- 普通のサイトの出典として Common Crawl を追加する（2026-12-20 決定）
-- 検索APIの状況（Google は新規受付終了、Brave は無料プラン廃止）から、ジャンル検索の代わりに
-- Common Crawl の URL 索引から無作為に選ぶ方式にした。スコアへの加点は 0（＝ordinary）。
insert into public.sources (name, kind, weight, url, note)
values ('Common Crawl', 'search', 0, 'https://commoncrawl.org/', 'URL索引から無作為に選んだ普通のサイト')
on conflict (name) do nothing;
