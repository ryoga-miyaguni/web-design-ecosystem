-- 「優れた」の基準を 3点 → 2点 に下げる（2026-12-20 決定）
-- 日本語の LP・コーポレートでは、アワード受賞かギャラリー3か所以上の掲載を満たすサイトが少なく、
-- MVP の200件が集まらないため。ギャラリー2か所以上の掲載、またはアワード受賞で excellent とする。
--   score >= 2 → excellent
--   score = 1  → intermediate（ギャラリー1か所のみ。MVPの分析からは外す）
--   score = 0  → ordinary（検索でのみ見つかったサイト）
create or replace view public.site_scores
with (security_invoker = true) as
select
  s.id as site_id,
  s.url,
  s.category,
  coalesce(sum(src.weight), 0)::int as score,
  count(*) filter (where src.kind = 'award')   as award_count,
  count(*) filter (where src.kind = 'gallery') as gallery_count,
  case
    when coalesce(sum(src.weight), 0) >= 2 then 'excellent'
    when coalesce(sum(src.weight), 0) >= 1 then 'intermediate'
    else 'ordinary'
  end as label
from public.sites s
left join public.source_listings sl on sl.site_id = s.id
left join public.sources src on src.id = sl.source_id
where s.is_active
group by s.id, s.url, s.category;
