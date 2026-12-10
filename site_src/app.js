// Patent decoder: the three pages (index, category, patent) render from the JSON in data/,
// written by build_site.py. Plain script, no build step.

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const params = new URLSearchParams(location.search);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

async function getJSON(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json();
}

function fail(err) {
  const local = location.protocol === 'file:';
  $('#app').innerHTML = `<div class='error'><span class='unicodeicon'>🙈</span>${esc(err.message || err)}
    ${local ? '<p>The pages read JSON files, which browsers refuse to do from file://.<br>' +
      'Serve the folder instead: <code>python -m http.server -d site</code> then open http://localhost:8000</p>' : ''}</div>`;
}

const ocrSpan = (text, ocr) =>
  ocr ? `<span class="ocr" title="read from the drawing by OCR">${esc(text)}</span>` : esc(text);

const pages = {index: indexPage, category: categoryPage, patent: patentPage};
pages[document.body.dataset.page]().catch(fail);


// ---------------------------------------------------------------- index

async function indexPage() {
  const cats = await getJSON('data/index.json');
  document.title = 'Patent decoder';
  const cards = cats.map(c => {
    const cpc = c.cpc.map(r => `<p class='cpc'><span class='sym'>${esc(r.symbol)}</span> ${esc(r.title)}</p>`).join('');
    const notes = `${cpc}<p class='notes'>${esc(c.notes)}</p>`;
    if (!c.n) {
      return `<div class='cat todo'><h2>${esc(c.name)}</h2>${notes}
        <div class='sub'>${esc(c.status)} · not downloaded</div></div>`;
    }
    const imgs = c.thumbs.map(t => `<img src="${esc(t)}" alt="">`).join('');
    return `<a class='cat' href="category.html?c=${esc(c.slug)}"><div class='thumbs'>${imgs}</div>
      <h2>${esc(c.name)}</h2>${notes}
      <div class='sub'>${c.n} of ${c.total} patents · ${c.from}–${c.to}</div></a>`;
  });
  $('#app').innerHTML = `
    <div class='pagehead'><h1>Patent decoder</h1><div class='sub'>categories</div></div>
    <div class='cats'>${cards.join('')}</div>`;
}


// ---------------------------------------------------------------- category

async function categoryPage() {
  const slug = params.get('c');
  const cat = await getJSON(`data/${encodeURIComponent(slug)}.json`);
  document.title = cat.name;

  $('#app').innerHTML = `
    <a class='back' href="index.html">🡄 all categories</a>
    <div class='pagehead'><h1>${esc(cat.name)}</h1></div>
    ${queryBox(cat)}
    ${timeline(cat)}
    <div id='filter'></div>
    <div id='list'></div>`;

  // click a subgroup row of the query box: only the patents with that code, or one below it
  const rows = cat.query.roots.flatMap(r => r.rows);
  const below = sym => {  // the code and its descendants (rows are the tree in pre-order)
    const i = rows.findIndex(r => r.symbol === sym);
    if (i < 0) return new Set();
    const out = new Set([sym]);
    for (let j = i + 1; j < rows.length && rows[j].depth > rows[i].depth; j++) out.add(rows[j].symbol);
    return out;
  };
  const inScheme = new Set(rows.map(r => r.symbol));
  const show = sub => {
    let pats = cat.patents, label = '';
    if (sub === 'none') {
      pats = pats.filter(p => !(p.cpc || []).some(c => inScheme.has(c)));
      label = 'no code in this group (found by title)';
    } else if (sub) {
      const codes = below(sub);
      pats = pats.filter(p => (p.cpc || []).some(c => codes.has(c)));
      const r = rows.find(r => r.symbol === sub);
      label = `<span class='sym'>${esc(sub)}</span> ${esc(r?.title)}${codes.size > 1 ? ' <i>and its subgroups</i>' : ''}`;
    }
    markStream(sub);
    const lane = (cat.lanes || []).find(l => l.sub === sub);
    $('#filter').innerHTML = sub ? `<div class='filter'><b>${pats.length}</b> of ${cat.patents.length} patents in ${label}
      <a href='#' class='clear'>✕ show all</a>${lane ? earliest(lane, slug) : ''}</div>` : '';
    $('#list').innerHTML = patentList(pats, slug);
    const url = new URL(location);
    sub ? url.searchParams.set('sub', sub) : url.searchParams.delete('sub');
    history.replaceState(null, '', url);
  };
  $('#app').addEventListener('click', e => {
    const tr = e.target.closest('.encart tr[data-sub], .timeline [data-sub]');
    if (!tr) return;
    const cur = new URLSearchParams(location.search).get('sub');
    show(tr.dataset.sub === cur ? null : tr.dataset.sub);
  });
  $('#filter').addEventListener('click', e => {
    if (e.target.closest('.clear')) { e.preventDefault(); show(null); }
  });
  show(params.get('sub'));
  drawStream(cat);
  let resizing;
  addEventListener('resize', () => { clearTimeout(resizing); resizing = setTimeout(() => drawStream(cat), 150); });
}

// Sorted streamgraph: one band per branch of the query's CPC codes (lanes, from build_site.py),
// thickness = patents found per 5 years (all the search results, not only the downloaded). At each
// time step the bands are re-stacked by size, the biggest at the bottom, around a centred baseline,
// so the bands cross where one method overtakes another. The 3 biggest lanes get the categorical
// hues (a sorted stack makes any two bands neighbours: 3 is the all-pairs-safe count), inks of old
// printed patents: oxblood, Prussian blue, ochre (validated: dataviz validate_palette.js --pairs all);
// the others alternate two paper greys. The legend and the tooltip name the bands.
const STREAM_BIN = 5, STREAM_H = 230;
const SERIES = ['#9b3b34', '#2d65a0', '#c19a4b'], GREYS = ['#d9d1c4', '#e9e3d8'];

function timeline(cat) {
  const lanes = cat.lanes || [];
  if (!lanes.length) return '';
  const colors = laneColors(lanes);
  const keys = lanes.map((l, i) => `<span class='tlkey' data-sub='${esc(l.sub)}' title='${esc(l.sub === 'none' ? l.title : l.sub + ' ' + l.title)}'>
      <i style='background:${colors[i]}'></i>${esc(l.name)} <small>${l.first[0]?.year ?? ''} · ${l.n}</small></span>`);
  return `<section class='timeline'><h4>Timeline</h4>
    <div class='stream'></div>
    <div class='tllegend'>${keys.join('')}</div>
    <p class='note'>patents found per 5 years, stacked biggest at the bottom: bands cross where one kind overtakes another ·
      legend: first year · patents found · a patent can be in several bands · click a band for its earliest patents</p>
    <div class='tltip' hidden></div></section>`;
}

function laneColors(lanes) {
  const rank = lanes.map((l, i) => i).sort((a, b) => lanes[b].n - lanes[a].n);
  const out = [];
  let g = 0;
  lanes.forEach((l, i) => {
    const r = rank.indexOf(i);
    out[i] = r < SERIES.length && l.sub !== 'none' ? SERIES[r] : GREYS[g++ % 2];
  });
  return out;
}

function drawStream(cat) {
  const box = $('.stream');
  if (!box) return;
  const lanes = cat.lanes, colors = laneColors(lanes);
  const years = lanes.flatMap(l => Object.keys(l.years).map(Number));
  const lo = Math.floor(Math.min(...years) / STREAM_BIN) * STREAM_BIN, hi = Math.max(...years);
  const nb = Math.floor((hi - lo) / STREAM_BIN) + 1;
  const v = lanes.map(l => {
    const c = new Array(nb).fill(0);
    for (const [y, n] of Object.entries(l.years)) c[Math.floor((y - lo) / STREAM_BIN)] += n;
    return c;
  });
  const W = box.clientWidth, H = STREAM_H, AX = 18, bw = W / nb, mid = H / 2;
  const totals = [...Array(nb).keys()].map(j => v.reduce((s, c) => s + c[j], 0));
  const k = (H - 8) / Math.max(...totals);

  // y0/y1 (screen) of every lane at every bin: sorted, biggest at the bottom, centred
  const top = lanes.map(() => []), bot = lanes.map(() => []);
  for (let j = 0; j < nb; j++) {
    const order = lanes.map((l, i) => i).sort((a, b) => v[b][j] - v[a][j] || a - b);
    let y = mid + totals[j] * k / 2;
    for (const i of order) {
      bot[i][j] = y;
      y -= v[i][j] * k;
      top[i][j] = y;
    }
  }
  const xs = [...Array(nb).keys()].map(j => (j + .5) * bw);
  const pts = (ys) => [[0, ys[0]], ...xs.map((x, j) => [x, ys[j]]), [W, ys[nb - 1]]];
  const curve = (ps) => ps.map(([x, y], n) => {
    if (n === 0) return `M${x.toFixed(1)},${y.toFixed(1)}`;
    const [px, py] = ps[n - 1], cx = ((px + x) / 2).toFixed(1);
    return `C${cx},${py.toFixed(1)} ${cx},${y.toFixed(1)} ${x.toFixed(1)},${y.toFixed(1)}`;
  }).join('');
  const bands = lanes.map((l, i) => {
    const up = pts(top[i]), down = pts(bot[i]).reverse();
    const d = curve(up) + 'L' + curve(down).slice(1) + 'Z';
    return `<path class='band' data-sub='${esc(l.sub)}' data-i='${i}' d='${d}' fill='${colors[i]}'/>`;
  });

  const ticks = [];
  for (let y = Math.ceil(lo / 20) * 20; y <= hi + STREAM_BIN; y += 20) {
    const x = (y - lo) / STREAM_BIN * bw;
    ticks.push(`<line x1='${x}' x2='${x}' y1='0' y2='${H + 4}'/><text x='${x}' y='${H + AX - 2}'>${y}</text>`);
  }
  box.innerHTML = `<svg width='${W}' height='${H + AX}' viewBox='0 0 ${W} ${H + AX}'>
    <g class='grid'>${ticks.join('')}</g><g class='bands'>${bands.join('')}</g>
    <line class='cross' y1='0' y2='${H}' hidden/></svg>`;

  // crosshair + tooltip: the 5 years under the pointer, every lane present, the hovered one in bold
  const svg = $('svg', box), tip = $('.tltip'), cross = $('.cross', svg);
  svg.addEventListener('mousemove', e => {
    const r = svg.getBoundingClientRect(), mx = e.clientX - r.left;
    const j = Math.min(nb - 1, Math.max(0, Math.floor(mx / bw)));
    const hov = e.target.closest('.band')?.dataset.i;
    const rows = lanes.map((l, i) => [i, v[i][j]]).filter(([, n]) => n).sort((a, b) => b[1] - a[1])
      .map(([i, n]) => `<div class='${String(i) === hov ? 'hov' : ''}'><i style='background:${colors[i]}'></i>${esc(lanes[i].name)}<b>${n}</b></div>`);
    tip.innerHTML = `<div class='th'>${lo + j * STREAM_BIN}–${lo + j * STREAM_BIN + STREAM_BIN - 1} · ${totals[j]} patents</div>${rows.join('')}`;
    tip.hidden = false;
    const sec = tip.parentElement.getBoundingClientRect();
    const left = r.left - sec.left + xs[j];
    tip.style.left = `${left + 14}px`;
    tip.style.top = `${r.top - sec.top + 6}px`;
    tip.classList.toggle('flip', left > sec.width - 260);
    cross.setAttribute('x1', xs[j]); cross.setAttribute('x2', xs[j]); cross.hidden = false;
  });
  svg.addEventListener('mouseleave', () => { tip.hidden = true; cross.hidden = true; });
  markStream(new URLSearchParams(location.search).get('sub'));
}

function markStream(sub) {
  const svg = $('.stream svg');
  if (!svg) return;
  svg.classList.toggle('has-sel', !!$(`.band[data-sub="${CSS.escape(sub || '')}"]`, svg));
  $$('[data-sub]').forEach(e => e.classList.toggle('selected', e.dataset.sub === sub));
}

function earliest(lane, slug) {
  const item = p => {
    const href = p.shown ? `patent.html?id=${esc(p.id)}&c=${esc(slug)}`
      : `https://worldwide.espacenet.com/patent/search?q=pn%3D${esc(p.id)}`;
    return `<li><span class='y'>${p.year}</span> <a href="${href}">${esc(p.title)}</a>${p.shown ? '' : ' 🔗'}
      <span class='who'>${esc(p.who)}${p.who ? ', ' : ''}${esc(p.country)}</span></li>`;
  };
  return `<div class='earliest'>earliest:<ul>${lane.first.map(item).join('')}</ul></div>`;
}

function patentList(patents, slug) {
  const byDecade = new Map();  // v1 grouped by decade
  for (const p of patents) {
    const d = Math.floor(p.year / 10) * 10;
    if (!byDecade.has(d)) byDecade.set(d, []);
    byDecade.get(d).push(p);
  }
  const groups = [...byDecade].map(([decade, pats]) => `
    <div class='yeargroup'>
      <div class='square square_year'><h2>${decade}</h2></div>
      <div class='listwrapper'>${pats.map(p => `
        <div class='linkanchor square'>
          <a href="patent.html?id=${esc(p.id)}&c=${esc(slug)}" class='linkbox'>
            <div class='imgwrapper square'><span class='isvisited'>•</span><img src="${esc(p.thumb)}" alt='🙈' loading="lazy"></div>
            <div class='infowrapper'><h5>${ocrSpan(p.title, p.title_ocr)}</h5>
              <div class='inventor'>${ocrSpan(p.inventor, p.inventor_ocr)}</div></div>
          </a>
        </div>`).join('')}
      </div>
    </div>`);
  return groups.join('') || "<div class='error'><span class='unicodeicon'>🙈</span> no patents here</div>";
}

function queryBox(cat) {
  const q = cat.query;
  const query = q.roots.map(r => `<dt>CPC code</dt><dd><span class='sym'>${esc(r.symbol)}</span> ${esc(r.title)}
    <div class='path'>in ${r.path.map(n => `<span title='${esc(n.title)}'>${esc(n.symbol)}</span>`).join(' › ')}</div></dd>`);
  if (q.words.length) {
    query.push(`<dt>${query.length ? 'or ' : ''}title has</dt><dd>` +
      q.words.map(w => `<span class='kw'>${esc(w)}</span>`).join(', ') + '</dd>');
  }
  if (q.dates.length) query.push(`<dt>published</dt><dd>${esc(q.dates.join(', '))}</dd>`);
  query.push(`<dt>raw</dt><dd><code>${esc(q.raw)}</code> <a href="${esc(q.espacenet)}">espacenet 🔗</a></dd>`);

  const ctry = Object.entries(q.countries).map(([c, n]) => `${esc(c)}&nbsp;${n}`).join(' · ');
  const results = `<dt>found</dt><dd><b>${cat.total}</b> patents</dd>
    <dt>by country</dt><dd>${ctry}</dd>
    <dt>shown below</dt><dd><b>${cat.patents.length}</b> downloaded, ${cat.n_figures} figures</dd>`;

  const rows = q.roots.flatMap(r => r.rows).map(r => `<tr data-sub='${esc(r.symbol)}' title='show only these patents'><td class='sym'>${esc(r.symbol)}</td>
    <td style='padding-left:${r.depth * 1.2 + .4}em'>${esc(r.title)}</td><td class='n'>${r.n || '–'}</td></tr>`);
  if (rows.length && q.unclassified) {
    rows.push(`<tr class='other' data-sub='none' title='show only these patents'><td class='sym'></td><td>no code in this group (found by title)</td>
      <td class='n'>${q.unclassified}</td></tr>`);
  }
  const sub = rows.length ? `<section class='wide'><h4>Per subgroup</h4><table class='cpctree'>${rows.join('')}</table>
    <p class='note'>a patent can carry several codes, so the counts overlap · click a row to show only its patents</p></section>` : '';

  return `<div class='encart'>
    <section><h4>Search query</h4><dl>${query.join('')}</dl></section>
    <section><h4>Results</h4><dl>${results}</dl></section>
    ${sub}</div>`;
}


// ---------------------------------------------------------------- patent

async function patentPage() {
  const id = params.get('id'), slug = params.get('c');
  const [p, cat] = await Promise.all([
    getJSON(`data/patent/${encodeURIComponent(id)}.json`),
    slug ? getJSON(`data/${encodeURIComponent(slug)}.json`).catch(() => null) : null,
  ]);
  document.title = p.id;
  const t = p.text;

  // previous / next in the category's timeline
  const nav = [`<a href="#sheet">drawing sheet ↓</a>`,
    `<a href="https://patents.google.com/patent/${esc(p.id)}">google patent 🔗</a>`,
    `<a href="https://worldwide.espacenet.com/patent/search?q=pn%3D${esc(p.id)}">espacenet 🔗</a>`];
  if (cat) {
    const i = cat.patents.findIndex(x => x.id === p.id);
    const link = x => `patent.html?id=${esc(x.id)}&c=${esc(slug)}`;
    if (i > 0) nav.push(`<a href="${link(cat.patents[i - 1])}">previous 🡐</a>`);
    if (i >= 0 && i + 1 < cat.patents.length) nav.push(`<a href="${link(cat.patents[i + 1])}">next 🡒</a>`);
  }

  const marks = ms => (ms || []).map(m => `<span class='mark' data-ref='${esc(m.ref)}'
    style='left:${m.box[0]}%;top:${m.box[1]}%;width:${m.box[2]}%;height:${m.box[3]}%'></span>`).join('');

  const figs = p.figures.length ? p.figures.map(f => {
    const label = f.captioned ? `Fig. ${f.label}` : '';
    const caption = label + (f.legend ? ` — ${f.legend}` : '');
    return `<figure id="fig${esc(f.label)}"><span class="markable" style="width:${f.dw}px">
        <img src="${esc(f.src)}" alt="nofig" class="zoomable" data-full="${esc(f.full)}" data-caption="${esc(caption)}">
        ${marks(f.marks)}</span>
      <figcaption>${label ? esc(label) : '&nbsp;'}${f.legend ? `<span class=legend>${esc(f.legend)}</span>` : ''}</figcaption>
    </figure>`;
  }).join('') : "<div class='error'><span class='unicodeicon'>🙈</span> no figures</div>";

  const classes = p.classes.map(c => `<div><span class='sym'>${esc(c.code)}</span> ${esc(c.chain.join(' › '))}</div>`)
    .concat(p.uspc.map(c => `<div><span class='sym'>US ${esc(c)}</span> old US classification</div>`));

  // why / what, as the patent states it ("The object of this invention is to ...")
  const pp = t?.purpose || {};
  const purpose = pp.why || pp.what ? `<div class='purpose'>${pp.why ? `<p><span class='k'>why</span> ${esc(pp.why)}</p>` : ''}
    ${pp.what && !t?.abridgment ? `<p><span class='k'>what</span> ${esc(pp.what)}</p>` : ''}</div>` : '';
  const abridg = t?.abridgment ? `<p class='abridgment' title='abridgment, by the British Patent Office'>
    ${t.abridgment.subject ? `<span class='subject'>${esc(t.abridgment.subject)}.</span> ` : ''}${t.abridgment.html}</p>` : '';

  // claims and description: paragraphs come marked up (escaped, with figref/ref spans) from build_site.py
  const sections = [['claims', 'Claims'], ['description', 'Description']]
    .filter(([k]) => t?.[k])
    .map(([k, name]) => `<details open><summary>${name} <span class='lang'>${esc(t[k].lang)}</span></summary>
      ${t[k].pars.map(x => x.h !== undefined ? `<h5>${esc(x.h)}</h5>` : `<p>${x.p}</p>`).join('')}</details>`);
  const text = sections.length ? `<div class='ptext'>${sections.join('')}
    <p class='note'>Text: EPO full-text OCR of the original document (OPS), unedited.</p></div>` : '';

  const parts = t?.parts.length ? `<div class='legende'><h4>Parts</h4><dl class='parts'>${t.parts.map(x =>
    `<dt class='ref${x.seen ? '' : ' unseen'}' data-ref='${esc(x.ref)}'>${esc(x.ref)}</dt>
     <dd data-ref='${esc(x.ref)}'>${esc(x.name)}</dd>`).join('')}</dl></div>` : '';

  $('#app').innerHTML = `
    ${cat ? `<a class='back' href="category.html?c=${esc(slug)}">🡄 ${esc(cat.name)}</a>` : `<a class='back' href="index.html">🡄 all categories</a>`}
    <div class='boite_info'>
      <span class='patentnumber'>${esc(p.id)}</span>
      <h1>${ocrSpan(p.title, p.title_ocr)}</h1>
      <div class="date_line">
        <span class='date' title="${esc(p.date)}">${p.year ?? ''}</span>
        <span class='inventor'>${ocrSpan(p.inventor, p.inventor_ocr)}</span>
        ${p.applicant ? `<span class='applicant'>for ${esc(p.applicant)}</span>` : ''}
      </div>
      ${purpose}
      ${classes.length ? `<div class='code_cpc'>${classes.join('')}</div>` : ''}
      ${abridg}
    </div>
    <div class='boite_view'>
      <div class='main'><div class='figures'>${figs}</div>${text}
        <section class='sheet' id='sheet'><h4>Drawing sheet</h4>
          <div class='markable'><img src="${esc(p.sheet.src)}" alt="sheet" loading="lazy" class="zoomable"
            width="${p.sheet.w}" height="${p.sheet.h}" data-full="${esc(p.sheet.full)}" data-pdf="${esc(p.sheet.pdf)}"
            data-caption="Drawing sheet">${marks(t?.sheet_marks)}</div>
        </section>
      </div>
      ${parts}
    </div>
    <p class='navlinks'>${nav.join('')}</p>`;

  if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  highlighting();
  viewer();
}

// hover a part (list, text or drawing) -> its sign lights up everywhere; hover "Fig. 2" -> the figure
function highlighting() {
  const light = (ref, on) => $$(`[data-ref="${CSS.escape(ref)}"]`).forEach(e => e.classList.toggle('hl', on));
  $$('[data-ref]').forEach(e => {
    e.addEventListener('mouseenter', () => light(e.dataset.ref, true));
    e.addEventListener('mouseleave', () => light(e.dataset.ref, false));
  });
  $$('.figref').forEach(a => {
    const figs = a.dataset.figs.split(' ').map(l => document.getElementById('fig' + l)).filter(Boolean);
    a.addEventListener('mouseenter', () => figs.forEach(f => f.classList.add('hl')));
    a.addEventListener('mouseleave', () => figs.forEach(f => f.classList.remove('hl')));
  });
}

// click a figure or the sheet: full-size view with a carousel of all the page's images
// (fit to screen; click the image for 100 %; ← → to browse; Esc closes)
function viewer() {
  document.body.insertAdjacentHTML('beforeend', `<div id='viewer' hidden>
    <div class='vbar'><span class='vcount'></span><span class='vcap'></span>
      <a class='vorig' target='_blank'>original image</a><a class='vpdf' target='_blank'>PDF</a>
      <span class='vhint'>click: 100 % / fit · ← →: browse · Esc: close</span><a class='vclose' href='#'>✕</a></div>
    <div class='vbody'><img alt=''><a class='vnav vprev' title='previous (←)'>‹</a><a class='vnav vnext' title='next (→)'>›</a></div>
    <div class='vstrip'></div></div>`);
  const v = $('#viewer'), img = $('.vbody img', v), body = $('.vbody', v), strip = $('.vstrip', v);
  const items = $$('img.zoomable');
  let cur = -1;

  const thumbs = items.map((el, i) => {
    const t = document.createElement('img');
    t.src = el.src; t.title = el.dataset.caption || ''; t.loading = 'lazy';
    t.addEventListener('click', e => { e.stopPropagation(); show(i); });
    strip.appendChild(t);
    return t;
  });
  const show = i => {
    cur = (i + items.length) % items.length;
    const el = items[cur];
    img.src = el.dataset.full; v.classList.remove('actual'); body.scrollTo(0, 0);
    $('.vcount', v).textContent = items.length > 1 ? `${cur + 1} / ${items.length}` : '';
    $('.vcap', v).textContent = el.dataset.caption || '';
    $('.vorig', v).href = el.dataset.full;
    const pdf = $('.vpdf', v); pdf.hidden = !el.dataset.pdf; pdf.href = el.dataset.pdf || '';
    thumbs.forEach((t, j) => t.classList.toggle('current', j === cur));
    thumbs[cur].scrollIntoView({block: 'nearest', inline: 'center'});
  };
  const open = i => { v.hidden = false; document.body.style.overflow = 'hidden'; show(i); };
  const close = () => { v.hidden = true; img.src = ''; document.body.style.overflow = ''; };

  items.forEach((el, i) => el.addEventListener('click', () => open(i)));
  img.addEventListener('click', e => { e.stopPropagation(); v.classList.toggle('actual'); });
  $('.vprev', v).addEventListener('click', e => { e.stopPropagation(); show(cur - 1); });
  $('.vnext', v).addEventListener('click', e => { e.stopPropagation(); show(cur + 1); });
  body.addEventListener('click', close);
  $('.vclose', v).addEventListener('click', e => { e.preventDefault(); close(); });
  if (items.length < 2) { $$('.vnav', v).forEach(a => a.hidden = true); strip.hidden = true; }
  document.addEventListener('keydown', e => {
    if (v.hidden) return;
    if (e.key === 'Escape') close();
    else if (e.key === 'ArrowLeft') show(cur - 1);
    else if (e.key === 'ArrowRight') show(cur + 1);
  });
}
