// ページ内で実行して、DOMとCSSから特徴量を計測する。
// page.evaluate(...) に関数式として渡す。戻り値はJSONにできる値のみ。
// 色に関する特徴（#8〜#11）はスクリーンショットから image_features.py で計測するので、ここでは扱わない。
() => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const docH = Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const scrollY = window.scrollY;

  // ---------- 共通ユーティリティ ----------
  const px = (v) => {
    const n = parseFloat(v);
    return Number.isFinite(n) ? n : 0;
  };
  const round = (v, d = 2) => (v == null || !Number.isFinite(v) ? null : Math.round(v * 10 ** d) / 10 ** d);

  const isVisible = (el, cs) => {
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
    if (parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };

  // ページ座標の矩形（スクロール位置に依存しない）
  const pageRect = (el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left, y: r.top + scrollY, w: r.width, h: r.height };
  };

  // 重み付き分位点
  const weightedQuantile = (pairs, q) => {
    const xs = pairs.filter(([v, w]) => Number.isFinite(v) && w > 0).sort((a, b) => a[0] - b[0]);
    const total = xs.reduce((s, [, w]) => s + w, 0);
    if (!total) return null;
    let acc = 0;
    for (const [v, w] of xs) {
      acc += w;
      if (acc >= total * q) return v;
    }
    return xs[xs.length - 1][0];
  };

  // 重み付き最頻値（値は丸めてから数える）
  const weightedMode = (pairs, step = 1) => {
    const m = new Map();
    for (const [v, w] of pairs) {
      if (!Number.isFinite(v) || !(w > 0)) continue;
      const k = Math.round(v / step) * step;
      m.set(k, (m.get(k) || 0) + w);
    }
    let best = null;
    let bestW = -1;
    for (const [k, w] of m) if (w > bestW) { best = k; bestW = w; }
    return best;
  };

  // WCAG の相対輝度とコントラスト比
  const parseColor = (s) => {
    const m = s && s.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const lum = ({ r, g, b }) => {
    const f = (c) => {
      c /= 255;
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const contrast = (a, b) => {
    const [l1, l2] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (l1 + 0.05) / (l2 + 0.05);
  };

  // 要素の背後にある背景色。背景画像に当たったら null（判定不能）
  const effectiveBg = (el) => {
    let node = el;
    while (node && node.nodeType === 1) {
      const cs = getComputedStyle(node);
      if (cs.backgroundImage && cs.backgroundImage !== 'none') return null;
      const c = parseColor(cs.backgroundColor);
      if (c && c.a >= 0.95) return c;
      node = node.parentElement;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  };

  // ---------- 文字を持つ要素の収集 ----------
  // 直下にテキストノードを持ち、見えている要素。重みは直下の文字数。
  const textEls = [];
  const all = document.body ? document.body.querySelectorAll('*') : [];
  for (const el of all) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'svg'].includes(el.tagName)) continue;
    let chars = 0;
    for (const n of el.childNodes) {
      if (n.nodeType === 3) chars += n.textContent.replace(/\s+/g, '').length;
    }
    if (!chars) continue;
    const cs = getComputedStyle(el);
    if (!isVisible(el, cs)) continue;
    textEls.push({ el, cs, chars, fs: px(cs.fontSize), rect: pageRect(el) });
  }
  const totalChars = textEls.reduce((s, t) => s + t.chars, 0);

  // ---------- 文字（#1〜#7） ----------
  const bodyFs = weightedMode(textEls.map((t) => [t.fs, t.chars]), 1);
  const isBody = (t) => bodyFs != null && Math.abs(t.fs - bodyFs) <= 1;
  const bodyEls = textEls.filter(isBody);

  const lineHeightRatio = (t) => {
    const lh = t.cs.lineHeight;
    if (lh === 'normal') return 1.2; // ブラウザ既定の概算
    return px(lh) / t.fs;
  };
  const letterSpacingEm = (t) => (t.cs.letterSpacing === 'normal' ? 0 : px(t.cs.letterSpacing) / t.fs);

  const maxFs = textEls.reduce((m, t) => Math.max(m, t.fs), 0);

  // 全文字数の1%以上を占める文字サイズだけを段階として数える（ノイズ除去）
  const sizeShare = new Map();
  for (const t of textEls) {
    const k = Math.round(t.fs);
    sizeShare.set(k, (sizeShare.get(k) || 0) + t.chars);
  }
  const fontSizeLevels = [...sizeShare.values()].filter((c) => c >= totalChars * 0.01).length;

  // font-family は指定の先頭を使う（実際に描画されたフォントはブラウザから取れないため）
  const famShare = new Map();
  for (const t of textEls) {
    const fam = t.cs.fontFamily.split(',')[0].trim().replace(/["']/g, '').toLowerCase();
    famShare.set(fam, (famShare.get(fam) || 0) + t.chars);
  }
  const fontFamilyCount = [...famShare.values()].filter((c) => c >= totalChars * 0.01).length;

  // 1行の文字数：本文要素の内容幅 ÷ 文字サイズ（和文は1文字 ≒ 1em）。2行以上ある要素だけを見る
  const cpl = [];
  for (const t of bodyEls) {
    const lines = t.rect.h / (lineHeightRatio(t) * t.fs);
    if (lines < 1.8) continue;
    const contentW = t.rect.w - px(t.cs.paddingLeft) - px(t.cs.paddingRight);
    cpl.push([contentW / t.fs, t.chars]);
  }

  // 本文のコントラスト比（背景が画像の要素は除外）
  const contrasts = [];
  for (const t of bodyEls) {
    const fg = parseColor(t.cs.color);
    const bg = effectiveBg(t.el);
    if (!fg || !bg) continue;
    contrasts.push([contrast(fg, bg), t.chars]);
  }

  // ---------- 面積の計算用グリッド ----------
  const CELL = 8;
  const makeGrid = (w, h) => ({ cols: Math.ceil(w / CELL), rows: Math.ceil(h / CELL), cells: new Uint8Array(Math.ceil(w / CELL) * Math.ceil(h / CELL)) });
  const paint = (g, r, y0 = 0) => {
    const c0 = Math.max(0, Math.floor(r.x / CELL));
    const c1 = Math.min(g.cols, Math.ceil((r.x + r.w) / CELL));
    const r0 = Math.max(0, Math.floor((r.y - y0) / CELL));
    const r1 = Math.min(g.rows, Math.ceil((r.y - y0 + r.h) / CELL));
    for (let row = r0; row < r1; row++) g.cells.fill(1, row * g.cols + c0, row * g.cols + c1);
  };
  const coverage = (g) => {
    let n = 0;
    for (const v of g.cells) n += v;
    return g.cells.length ? n / g.cells.length : 0;
  };

  // 画像的な要素：img, picture, video, canvas, 大きめのsvg, 背景画像を持つ要素
  const mediaRects = [];
  for (const el of all) {
    const tag = el.tagName.toLowerCase();
    const cs = getComputedStyle(el);
    if (!isVisible(el, cs)) continue;
    let isMedia = ['img', 'video', 'canvas', 'picture', 'iframe'].includes(tag);
    if (tag === 'svg') {
      const r = el.getBoundingClientRect();
      isMedia = r.width * r.height >= 64 * 64; // 小さなアイコンは除外
    }
    if (!isMedia && cs.backgroundImage && /url\(/.test(cs.backgroundImage)) isMedia = true;
    if (isMedia) mediaRects.push(pageRect(el));
  }

  // ---------- レイアウト（#13〜#18） ----------
  // #13 ファーストビューの余白率：最初の画面で、文字にも画像にも覆われていない面積の割合
  const fv = makeGrid(vw, vh);
  for (const t of textEls) if (t.rect.y < vh) paint(fv, t.rect);
  for (const r of mediaRects) if (r.y < vh) paint(fv, r);
  const fvWhitespace = 1 - coverage(fv);

  // #14 コンテンツの最大幅：文字要素の幅の重み付き90パーセンタイル
  const contentWidth = weightedQuantile(textEls.map((t) => [Math.min(t.rect.w, vw), t.chars]), 0.9);

  // #15 セクション：body から「子が1つで親とほぼ同じ高さ」のラッパーを下りていき、
  // 最初に子が複数に分かれた階層の、高さ80px以上の子をセクションとみなす
  let root = document.body;
  for (let i = 0; i < 20 && root; i++) {
    const kids = [...root.children].filter((c) => {
      const cs = getComputedStyle(c);
      return isVisible(c, cs) && cs.position !== 'fixed' && cs.position !== 'absolute';
    });
    const big = kids.filter((c) => c.getBoundingClientRect().height >= root.getBoundingClientRect().height * 0.9);
    if (kids.length === 1 || (big.length === 1 && kids.length <= 2)) root = big[0] || kids[0];
    else break;
  }
  const sections = root
    ? [...root.children].filter((c) => {
        const cs = getComputedStyle(c);
        return isVisible(c, cs) && cs.position !== 'fixed' && c.getBoundingClientRect().height >= 80;
      })
    : [];

  // #16 セクション内の上下の余白：セクションの上端から最初の内容まで、最後の内容から下端まで
  const contentRects = [...textEls.map((t) => ({ r: t.rect, el: t.el })), ...mediaRects.map((r) => ({ r, el: null }))];
  const gaps = [];
  for (const sec of sections) {
    const sr = pageRect(sec);
    const inside = contentRects.filter(({ r, el }) => (el ? sec.contains(el) : true) && r.y >= sr.y - 1 && r.y + r.h <= sr.y + sr.h + 1);
    if (!inside.length) continue;
    const top = Math.min(...inside.map(({ r }) => r.y)) - sr.y;
    const bottom = sr.y + sr.h - Math.max(...inside.map(({ r }) => r.y + r.h));
    gaps.push(Math.max(0, top), Math.max(0, bottom));
  }
  const mean = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
  const std = (xs) => {
    const m = mean(xs);
    return xs.length ? Math.sqrt(xs.reduce((s, x) => s + (x - m) ** 2, 0) / xs.length) : null;
  };

  // #17 中央揃えの比率（文字数ベース）
  const centerChars = textEls.filter((t) => t.cs.textAlign === 'center').reduce((s, t) => s + t.chars, 0);

  // #18 画像の面積比（ページ全体に対して、重なりは1回だけ数える）
  const whole = makeGrid(vw, docH);
  for (const r of mediaRects) paint(whole, r);
  const imageArea = coverage(whole);

  // ---------- 装飾（#19, #20） ----------
  // #19 角丸：背景か枠線を持つ要素の border-radius
  const radii = [];
  let motionCount = 0;
  for (const el of all) {
    const cs = getComputedStyle(el);
    if (!isVisible(el, cs)) continue;
    const hasBox =
      (parseColor(cs.backgroundColor) || { a: 0 }).a > 0 || px(cs.borderTopWidth) > 0 || el.tagName === 'IMG';
    const rad = px(cs.borderTopLeftRadius);
    if (hasBox && rad > 0) {
      const r = el.getBoundingClientRect();
      // 円（高さの半分以上の角丸）は「pill」として 9999 にまとめる
      radii.push(rad >= Math.min(r.width, r.height) / 2 ? 9999 : Math.round(rad));
    }
    // #20 動き：transition か animation が設定された要素
    const hasTransition = cs.transitionDuration.split(',').some((d) => px(d) > 0);
    const hasAnimation = cs.animationName && cs.animationName !== 'none';
    if (hasTransition || hasAnimation) motionCount++;
  }
  const radiusCounts = new Map();
  for (const r of radii) radiusCounts.set(r, (radiusCounts.get(r) || 0) + 1);
  const radiusMode = radii.length ? [...radiusCounts.entries()].sort((a, b) => b[1] - a[1])[0][0] : 0;

  return {
    // 文字
    body_font_size_px: round(bodyFs, 1),
    body_line_height_ratio: round(weightedQuantile(bodyEls.map((t) => [lineHeightRatio(t), t.chars]), 0.5)),
    body_letter_spacing_em: round(weightedQuantile(bodyEls.map((t) => [letterSpacingEm(t), t.chars]), 0.5), 3),
    heading_to_body_ratio: round(bodyFs ? maxFs / bodyFs : null),
    font_size_levels: fontSizeLevels,
    font_family_count: fontFamilyCount,
    body_chars_per_line: round(weightedQuantile(cpl, 0.5), 1),
    // 色（コントラストのみDOMから）
    body_contrast_ratio: round(weightedQuantile(contrasts, 0.5)),
    // レイアウト
    fv_whitespace_ratio: round(fvWhitespace, 3),
    content_max_width_px: round(contentWidth, 0),
    section_count: sections.length,
    section_space_mean_px: round(mean(gaps), 1),
    section_space_std_px: round(std(gaps), 1),
    center_align_ratio: round(totalChars ? centerChars / totalChars : null, 3),
    image_area_ratio: round(imageArea, 3),
    // 装飾
    radius_distinct_count: radiusCounts.size,
    radius_mode_px: radiusMode,
    motion_element_count: motionCount,
    // 補助情報（特徴量ではないが、品質確認に使う）
    _meta: {
      viewport_width: vw,
      viewport_height: vh,
      page_height: docH,
      total_chars: totalChars,
      text_element_count: textEls.length,
      media_element_count: mediaRects.length,
      title: document.title,
      lang: document.documentElement.lang || null,
    },
  };
}
