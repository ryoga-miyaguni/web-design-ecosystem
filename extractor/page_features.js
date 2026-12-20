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

  // ---------- 文字のまとまり（ブロック）の収集 ----------
  // テキストノードを、最も近いブロック要素（display が inline 系・contents 以外）ごとにまとめる。
  // 1文字ずつ span で包むアニメーション（split text）でも、段落を1つのまとまりとして扱える。
  // 各ブロックの文字の見た目は、そのブロック内で最も文字数の多いスタイル（親要素の computed style）で代表させる。
  const all = document.body ? document.body.querySelectorAll('*') : [];
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'svg', 'SVG']);
  const csCache = new Map();
  const style = (el) => {
    let cs = csCache.get(el);
    if (!cs) { cs = getComputedStyle(el); csCache.set(el, cs); }
    return cs;
  };
  const isInline = (cs) => cs.display.startsWith('inline') || cs.display === 'contents' || cs.display.startsWith('ruby');
  const blockOf = (el) => {
    let node = el;
    while (node && node !== document.body && isInline(style(node))) node = node.parentElement;
    return node || document.body;
  };

  const blocks = new Map(); // block要素 → { chars, styles: Map(親要素 → 文字数) }
  const styleRuns = []; // [computed style, 文字数]：文字サイズの段階数やフォント数に使う
  const textRects = []; // 文字が描画された行の矩形：余白率やセクション内の余白に使う
  if (document.body) {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const chars = n.textContent.replace(/\s+/g, '').length;
      if (!chars) continue;
      const parent = n.parentElement;
      if (!parent || parent.closest('script,style,noscript,template,svg')) continue;
      const pcs = style(parent);
      if (!isVisible(parent, pcs)) continue;
      const block = blockOf(parent);
      if (SKIP.has(block.tagName)) continue;
      let b = blocks.get(block);
      if (!b) { b = { chars: 0, styles: new Map() }; blocks.set(block, b); }
      b.chars += chars;
      b.styles.set(parent, (b.styles.get(parent) || 0) + chars);
      styleRuns.push([pcs, chars]);
      // 実際に描画された行の矩形（ブロック全体ではなく、文字のある部分だけ）
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const r of range.getClientRects()) {
        if (r.width > 0 && r.height > 0) {
          textRects.push({ r: { x: r.left, y: r.top + scrollY, w: r.width, h: r.height }, el: parent });
          // まとまりごとに、文字が実際に描かれた左端・右端（行の幅）を覚えておく
          b.left = Math.min(b.left ?? Infinity, r.left);
          b.right = Math.max(b.right ?? -Infinity, r.right);
        }
      }
    }
  }
  const textEls = [];
  for (const [el, b] of blocks) {
    const [dominant] = [...b.styles.entries()].sort((x, y) => y[1] - x[1])[0];
    const cs = style(dominant);
    const bcs = style(el);
    textEls.push({ el, cs, bcs, chars: b.chars, fs: px(cs.fontSize), rect: pageRect(el), inkWidth: b.right > b.left ? b.right - b.left : null, vertical: bcs.writingMode.startsWith('vertical') });
  }
  const totalChars = textEls.reduce((s, t) => s + t.chars, 0);

  // ---------- 文字（#1〜#7） ----------
  // 本文 = 20文字以上の文章のまとまり。見出しや短いラベルが多いページでも、文章の文字サイズを拾うため
  const BODY_MIN_CHARS = 20;
  const prose = textEls.filter((t) => t.chars >= BODY_MIN_CHARS);
  const bodyBase = prose.length ? prose : textEls;
  const bodyFs = weightedMode(bodyBase.map((t) => [t.fs, t.chars]), 1);
  const isBody = (t) => bodyFs != null && Math.abs(t.fs - bodyFs) <= 1;
  const bodyEls = bodyBase.filter(isBody);

  const lineHeightRatio = (t) => {
    const lh = t.cs.lineHeight;
    if (lh === 'normal') return 1.2; // ブラウザ既定の概算
    return px(lh) / t.fs;
  };
  const letterSpacingEm = (t) => (t.cs.letterSpacing === 'normal' ? 0 : px(t.cs.letterSpacing) / t.fs);

  const maxFs = textEls.reduce((m, t) => Math.max(m, t.fs), 0);

  // 全文字数の1%以上を占める文字サイズだけを段階として数える（ノイズ除去）
  const sizeShare = new Map();
  for (const [cs, c] of styleRuns) {
    const k = Math.round(px(cs.fontSize));
    sizeShare.set(k, (sizeShare.get(k) || 0) + c);
  }
  const fontSizeLevels = [...sizeShare.values()].filter((c) => c >= totalChars * 0.01).length;

  // font-family は指定の先頭を使う（実際に描画されたフォントはブラウザから取れないため）
  const famShare = new Map();
  for (const [cs, c] of styleRuns) {
    const fam = cs.fontFamily.split(',')[0].trim().replace(/["']/g, '').toLowerCase();
    famShare.set(fam, (famShare.get(fam) || 0) + c);
  }
  const fontFamilyCount = [...famShare.values()].filter((c) => c >= totalChars * 0.01).length;

  // 1行の文字数：本文ブロックの内容幅 ÷ 文字サイズ（和文は1文字 ≒ 1em）。2行以上あるブロックだけを見る。
  // 縦書きは高さが行の長さ、幅が行の積み重なりになる
  const cpl = [];
  for (const t of bodyEls) {
    const along = t.vertical ? t.rect.h - px(t.bcs.paddingTop) - px(t.bcs.paddingBottom) : t.rect.w - px(t.bcs.paddingLeft) - px(t.bcs.paddingRight);
    const across = t.vertical ? t.rect.w : t.rect.h;
    const lines = across / (lineHeightRatio(t) * t.fs);
    if (lines < 1.8) continue;
    cpl.push([along / t.fs, t.chars]);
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
  for (const { r } of textRects) if (r.y < vh) paint(fv, r);
  // 塗りのある箱（ページの地の色と違う背景色、グラデーションなどの背景）も「埋まっている」とみなす。
  // ただし最初の画面の6割以上を覆う箱は、全体の背景なので数えない
  const pageBg = parseColor(style(document.body).backgroundColor);
  const baseBg = pageBg && pageBg.a > 0.5 ? pageBg : parseColor(style(document.documentElement).backgroundColor) || { r: 255, g: 255, b: 255, a: 1 };
  const differs = (c) => c && c.a > 0.5 && Math.abs(c.r - baseBg.r) + Math.abs(c.g - baseBg.g) + Math.abs(c.b - baseBg.b) > 24;
  // v0.5.0：枠線や影で形が見える箱（CSSで描いた画面・カード）も数える。
  // 大きな箱は、ページ全体の地（高さが画面2枚分を超える）なら数えない。最初の画面だけの色面（ヒーロー）は数える
  const hasEdge = (cs) => {
    const bw = ['Top', 'Right', 'Bottom', 'Left'].filter((sd) => parseFloat(cs[`border${sd}Width`]) > 0 && cs[`border${sd}Style`] !== 'none' && differs(parseColor(cs[`border${sd}Color`])));
    return bw.length >= 3 || (cs.boxShadow && cs.boxShadow !== 'none');
  };
  for (const el of all) {
    const r = el.getBoundingClientRect();
    if (r.top >= vh || r.bottom <= 0) continue;
    if (r.width * r.height >= vw * vh * 0.6 && r.height > vh * 2) continue;
    const cs = style(el);
    if (!isVisible(el, cs)) continue;
    const filled = (cs.backgroundImage && cs.backgroundImage !== 'none') || differs(parseColor(cs.backgroundColor));
    const edged = r.width * r.height < vw * vh * 0.6 && r.width >= 48 && r.height >= 48 && hasEdge(cs);
    if (filled || edged) paint(fv, pageRect(el));
  }
  for (const r of mediaRects) if (r.y < vh) paint(fv, r);
  const fvWhitespace = 1 - coverage(fv);

  // #14 コンテンツの最大幅：文字が実際に描かれた幅（v0.4.0 から。以前は箱の幅で、短い見出しも画面幅に数えていた）の
  // 文字数で重み付けした90パーセンタイル。縦書きは箱の幅を使う
  const contentWidth = weightedQuantile(textEls.map((t) => [Math.min(t.vertical || t.inkWidth == null ? t.rect.w : t.inkWidth, vw), t.chars]), 0.9);

  // #15 セクション：body から「子が1つで親とほぼ同じ高さ」のラッパーを下りていき、
  // 最初に子が複数に分かれた階層の、高さ80px以上の子をセクションとみなす
  let root = document.body;
  for (let i = 0; i < 20 && root; i++) {
    const kids = [...root.children].filter((c) => {
      const cs = getComputedStyle(c);
      return isVisible(c, cs) && cs.position !== 'fixed' && cs.position !== 'absolute';
    });
    const rootH = root.getBoundingClientRect().height;
    const big = kids.filter((c) => c.getBoundingClientRect().height >= rootH * 0.9);
    // header / main / footer のように、1つの子がページの大半（6割以上）を占め、その中が複数に分かれているなら、
    // その子の中をセクションとみなす（v0.4.0 で追加。以前は main 全体を1セクションと数えていた）
    const dominant = kids.filter((c) => c.getBoundingClientRect().height >= rootH * 0.6 && c.children.length >= 2);
    if (kids.length === 1 || (big.length === 1 && kids.length <= 2)) root = big[0] || kids[0];
    else if (dominant.length === 1) root = dominant[0];
    else break;
  }
  const sections = root
    ? [...root.children].filter((c) => {
        const cs = getComputedStyle(c);
        return isVisible(c, cs) && cs.position !== 'fixed' && c.getBoundingClientRect().height >= 80;
      })
    : [];

  // #16 セクション内の上下の余白：セクションの上端から最初の内容まで、最後の内容から下端まで
  const contentRects = [...textRects, ...mediaRects.map((r) => ({ r, el: null }))];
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
  const centerChars = textEls.filter((t) => t.bcs.textAlign === 'center').reduce((s, t) => s + t.chars, 0);

  // #18 画像の面積比（ページ全体に対して、重なりは1回だけ数える）
  const whole = makeGrid(vw, docH);
  for (const r of mediaRects) paint(whole, r);
  const imageArea = coverage(whole);

  // ---------- 装飾（#19, #20） ----------
  // #19 角丸：背景か枠線を持つ要素の border-radius
  const radii = [];
  const motionUnits = new Set(); // キーフレームアニメーションのあるまとまり
  const transitionUnits = new Set(); // transition が設定されたまとまり
  let boxCount = 0; // 見えているブロック要素の数（transition の割合の分母）
  for (const el of all) {
    const cs = style(el);
    if (!isVisible(el, cs)) continue;
    const inline = isInline(cs);
    if (!inline) boxCount++;
    const hasBox =
      (parseColor(cs.backgroundColor) || { a: 0 }).a > 0 || px(cs.borderTopWidth) > 0 || el.tagName === 'IMG';
    const rad = px(cs.borderTopLeftRadius);
    if (hasBox && rad > 0) {
      const r = el.getBoundingClientRect();
      const short = Math.min(r.width, r.height);
      // 12px未満の点や飾りは数えない。円（短辺の半分以上の角丸）は「pill」として 9999 にまとめる
      if (short >= 12) radii.push(rad >= short / 2 ? 9999 : Math.round(rad));
    }
    // #20 動き：キーフレームアニメーション（animation-name）が設定された要素。
    // transition はサイト制作ツールが全要素に既定で付けることがある（Studio など）ため、別の補助指標にする。
    // 1文字ずつの span などインライン要素は、属するブロック1つとして数える
    const unit = inline ? blockOf(el) : el;
    if (cs.animationName && cs.animationName !== 'none') motionUnits.add(unit);
    if (cs.transitionDuration.split(',').some((d) => px(d) > 0)) transitionUnits.add(unit);
  }
  const motionCount = motionUnits.size;
  const radiusCounts = new Map();
  for (const r of radii) radiusCounts.set(r, (radiusCounts.get(r) || 0) + 1);
  const radiusMode = radii.length ? [...radiusCounts.entries()].sort((a, b) => b[1] - a[1])[0][0] : 0;

  // ---------- 制作時期の手がかり（特徴量ではなく、分析で「最近のサイトどうし」に絞るために使う） ----------
  // 著作権表記の年：「© 2019-2025」「Copyright (C) 2024」などの最大の年。JSで毎年自動更新しているサイトもあるので目安
  const thisYear = new Date().getFullYear();
  const text = document.body ? document.body.innerText : '';
  let copyrightYear = null;
  for (const m of text.matchAll(/(?:©|ⓒ|copyright|\(c\)|コピーライト)[^\n]{0,40}?((?:19|20)\d{2})(?:\s*[-–—〜~]\s*((?:19|20)\d{2}))?/gi)) {
    for (const y of [m[1], m[2]]) {
      const n = y ? parseInt(y, 10) : NaN;
      if (n >= 1995 && n <= thisYear + 1 && (copyrightYear === null || n > copyrightYear)) copyrightYear = n;
    }
  }
  // 新しめの技術を使っているか（CSSグリッド、画像の遅延読み込み、WebP/AVIF）と、古いライブラリ（jQuery）
  let usesGrid = false;
  for (const el of all) {
    const d = style(el).display;
    if (d === 'grid' || d === 'inline-grid') { usesGrid = true; break; }
  }
  const imgs = [...document.images];
  const tech = {
    css_grid: usesGrid,
    lazy_images: imgs.some((i) => i.loading === 'lazy'),
    modern_images: imgs.some((i) => /\.(webp|avif)(\?|$)/i.test(i.currentSrc || i.src || '')) ||
      [...document.querySelectorAll('picture source[type]')].some((s) => /webp|avif/.test(s.type)),
    jquery: typeof window.jQuery === 'function',
  };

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
    transition_element_ratio: round(boxCount ? transitionUnits.size / boxCount : null, 3),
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
      copyright_year: copyrightYear,
      tech,
      modern_tech_score: [tech.css_grid, tech.lazy_images, tech.modern_images, !tech.jquery].filter(Boolean).length,
    },
  };
}
