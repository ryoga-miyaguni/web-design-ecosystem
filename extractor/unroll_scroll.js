// 内側の箱がスクロールする作り（html/body の高さが画面1枚分で、中の要素がスクロールする）のページを、
// ふつうにページ全体がスクロールする状態に戻す。page.evaluate(...) に関数式として渡す。
// 戻り値：{ unrolled: 伸ばしたか, before: 伸ばす前のページの高さ, after: 伸ばした後の高さ, selector: 対象の要約 }
() => {
  const vh = window.innerHeight;
  const docHeight = () => Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const before = docHeight();
  if (!document.body || before > vh + 10) return { unrolled: false, before, after: before, selector: null };

  // 画面の大部分を占め、中身が画面より大きい要素の中で、いちばん中身の長いものを探す
  let best = null;
  for (const el of document.body.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.height < vh * 0.6 || r.width < window.innerWidth * 0.6) continue;
    if (el.scrollHeight <= r.height + 200) continue;
    if (!best || el.scrollHeight > best.scrollHeight) best = el;
  }
  if (!best) return { unrolled: false, before, after: before, selector: null };

  // 対象とその祖先の高さ・はみ出し・固定配置を解除する。transform（スクロールを演出するライブラリが使う）も外す
  const unlock = (el) => {
    const s = el.style;
    s.setProperty('height', 'auto', 'important');
    s.setProperty('max-height', 'none', 'important');
    s.setProperty('overflow', 'visible', 'important');
    if (getComputedStyle(el).position === 'fixed') s.setProperty('position', 'relative', 'important');
  };
  unlock(document.documentElement);
  unlock(document.body);
  for (let node = best; node && node !== document.body; node = node.parentElement) unlock(node);
  best.style.setProperty('transform', 'none', 'important');

  const after = docHeight();
  const id = best.id ? `#${best.id}` : '';
  const cls = typeof best.className === 'string' && best.className.trim() ? `.${best.className.trim().split(/\s+/)[0]}` : '';
  return { unrolled: after > before + 10, before, after, selector: `${best.tagName.toLowerCase()}${id}${cls}` };
}
