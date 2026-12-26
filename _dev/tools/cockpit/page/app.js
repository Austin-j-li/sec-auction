// The audit page: the filing with its ledger in the margin and the nine numbers on top. The bidders have a map of their own.
const app = document.getElementById('app');
let SETUP, D, FILING, S;
// `editing` is the open form, which stays as typed while the page is drawn again. `all`: the whole filing is shown.
const DRAFTS = {};  // comments typed and not yet sent, by event
const fresh = () => ({ picked: null, editing: null, adding: null, bidder: null, all: false, map: false, sale: null });

async function ask(path, body) {
  const reply = await fetch(`/api/${path}`, body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const got = await reply.json();
  if (!reply.ok) throw Error(got.error);
  return got;
}
const slug = () => decodeURIComponent(location.pathname.match(/^\/deal\/([^/]+)/)?.[1] || '');

async function start() {
  try {
    SETUP = await ask('setup');
    if (!slug()) return deals(await ask('deals'));
    S = fresh();
    [D, FILING] = await Promise.all([ask(`deal/${slug()}`), ask(`filing/${slug()}`)]);
    document.title = `${D.doc.deal.target}: audit`;
    draw();
  } catch (error) { app.replaceChildren(el('main', 'plain', el('p', 'bad', error.message))); }
}

function deals(rows) {
  const link = r => { const a = el('a', '', r.target); a.href = `/deal/${r.deal}`; return a; };
  const state = r => (r.signed_by ? el('span', 'ok', `Signed off by ${person(r.signed_by)}, ${fullDay(r.signed_at)}`) : r.checked || r.who !== 'reader' ? 'In progress' : 'Not audited');
  const lines = rows.map(r => el('tr', '', el('td', '', link(r)), el('td', '', r.whole ? 'Random check' : ''), el('td', '', state(r)), el('td', '', r.comments > 0 && plural(r.comments, 'comment'))));
  const find = el('input'), none = el('p', 'muted', 'No deal has this name.');
  find.type = 'search'; find.placeholder = 'Find a deal'; find.ariaLabel = 'Find a deal';
  find.oninput = () => {
    const asked = find.value.trim().toLowerCase();
    lines.forEach((line, i) => { line.hidden = !rows[i].target.toLowerCase().includes(asked); });
    none.hidden = lines.some(line => !line.hidden);
  };
  none.hidden = true;
  app.replaceChildren(el('main', 'plain', el('h1', '', 'Deals'), rows.length ? [find, el('table', 'deals', lines), none] : el('p', '', 'No ledgers yet.')));
}

// ── What the ledger says ────────────────────────────────────────────────────
const event = id => D.doc.events.find(e => e.id === id);
const names = ids => ids.map(id => D.doc.bidders.find(b => b.id === id)?.name || id).join(', ');
const short = () => D.doc.deal.target.replace(/,? (Inc\.?|Corporation|Corp\.?|Company|Co\.|Limited|Ltd\.?|plc|Incorporated|Holdings,? Inc\.?).*$/i, '');
const offerRows = id => D.offers.filter(o => o.event === id);
const rowOf = e => (e.type === 'round' ? D.rounds.find(r => r.event === e.id) : offerRows(e.id)[0]);
const title = e => headline(e, names, rowOf(e), short());
// What is left to check, down the page.
const below = (a, b) => D.at[a.id][0] - D.at[b.id][0] || D.at[a.id][1] - D.at[b.id][1];
const pointsOn = id => D.open.filter(p => p.events.includes(id));
const toCheck = () => D.doc.events.filter(e => !D.checks[e.id]).sort(below);
const shownValue = n => (n.key === 'signed' && n.value !== 'none' ? fullDay(n.value) : n.value);
// The program's message with the page's own names for fields and events.
const plain = text => text.replace(/^\w+(?: [\w.]+)?: /, '').replace(/'(\w+)' is a required property/, 'Fill in `$1`.').replace(/`(\w+)`/g, (_, f) => `“${NAMES[f] || KIND[f] || words(f)}”`);

async function act(path, body) {
  try {
    D = await ask(`${path}/${D.deal}`, { n: D.n, ...body });
    return true;
  } catch (error) { alert(error.message); return false; }
}
async function save(change, why, then = {}) {
  const before = D.doc.events.map(e => e.id);
  if (!await act('save', { change, why })) return false;
  const added = D.doc.events.find(e => !before.includes(e.id));
  Object.assign(S, { editing: null, adding: null, bidder: null, picked: added?.id ?? S.picked }, then);
  draw();
  keepInView();
  return true;
}

// What a change does to the nine numbers and to what the losers would pay, and what it leaves to settle.
async function effect(change) {
  let after;
  try { after = await ask(`preview/${D.deal}`, { change }); } catch (error) { return { ok: false, node: el('p', 'effect bad', error.message) }; }
  if (after.refused) return { ok: false, node: el('p', 'effect bad', plain(after.refused)) };
  const rows = view => new Map([...view.numbers.map(n => [n.key, { label: n.label, value: n.value }]), ...view.worth.map(w => [w.key, { label: `${w.name} would pay`, value: w.value }])]);
  const old = rows(D), now = rows(after), lines = [];
  for (const [k, { label, value }] of now) if (old.get(k)?.value !== value) lines.push(el('p', '', `${label}: `, old.has(k) && [el('s', '', old.get(k).value), ' → '], el('b', '', value)));
  for (const [k, { label, value }] of old) if (!now.has(k)) lines.push(el('p', '', `${label}: `, el('s', '', value), ' → not a loser any more'));
  const news = kind => after[kind].filter(x => !D[kind].some(o => o.message === x.message)).map(x => plain(x.message));
  return { ok: true, node: el('div', `effect${lines.length ? ' hit' : ''}`, lines.length ? lines : el('p', '', 'None of the numbers changes.'),
    news('errors').map(m => el('p', 'bad', `Then still to settle: ${m}`)), news('warnings').map(m => el('p', 'warn', m))) };
}

// ── The page ────────────────────────────────────────────────────────────────
// What was clicked (`held`) stays under the mouse, and the text slides to it.
function pick(id, scroll = true, held = '') {
  const top = () => { const node = held && document.querySelector(held); return node?.offsetParent ? node.getBoundingClientRect().top : NaN; };
  const at = id && D.at[id], y = scrollY, was = top(), sameText = !S.map && (!at || shown(at[0]));
  Object.assign(S, { picked: id, editing: null, adding: null, bidder: null, map: false });
  if (at && !shown(at[0])) S.all = true;
  draw();
  const passage = scroll && at && document.querySelector(`[data-p="${at[0]}"]`);
  if (passage) (passage.querySelector('mark.on') || passage).scrollIntoView({ block: 'center' });
  const moved = top() - was;
  if (Math.abs(moved) < (scroll ? 80 : Infinity)) scrollBy(0, moved);
  if (sameText) slide(scrollY - y, held && document.querySelector(held));
}
function slide(by, held) {
  if (Math.abs(by) < 2 || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  for (const node of document.querySelectorAll('.text, .card:not(.open)')) {
    if (node !== held) node.animate([{ transform: `translateY(${by}px)` }, { transform: 'none' }], { duration: 300 + Math.min(400, Math.abs(by) / 10), easing: 'ease-out' });
  }
}
// A tall form can leave its sentence above the screen once it closes.
function keepInView() {
  const at = document.querySelector('mark.on')?.getBoundingClientRect();
  if (at && (at.top < 120 || at.bottom > innerHeight)) document.querySelector('mark.on').scrollIntoView({ block: 'center' });
}
// Draw again without losing the reader's place in the filing.
function redraw() {
  const lines = [...document.querySelectorAll('[data-p]')], line = lines.find(p => p.getBoundingClientRect().bottom > 120) || lines.at(-1), top = line.getBoundingClientRect().top;
  draw();
  const now = document.querySelector(`[data-p="${line.dataset.p}"]`);
  scrollBy(0, now ? now.getBoundingClientRect().top - top : -scrollY);
}
const shown = i => S.all || (i >= D.background[0] && i <= D.background[1]);

function draw() {
  const y = scrollY;
  const home = el('a', '', 'Deals');
  home.href = '/';
  const source = el('a', 'muted', D.filed);
  source.href = D.source; source.target = '_blank'; source.rel = 'noreferrer';
  const top = el('header', 'top', home, el('h1', '', short()), source, el('span', 'grow'),
    el('span', '', D.signed ? `Signed off by ${person(D.signed.who)}` : `${D.whole ? 'Random check: ' : ''}${D.doc.events.length - toCheck().length} of ${D.doc.events.length} entries checked`),
    D.trail.length > 0 && button('', 'Undo last change', async () => { if (await act('undo', {})) { S = { ...fresh(), all: S.all, map: S.map }; draw(); } }),
    !S.map && button('', S.all ? 'Background section only' : 'Whole filing', () => { S.all = !S.all; redraw(); }),
    button('', S.map ? 'Back to the filing' : 'Bidder map', () => { if (!S.map) S.y = scrollY; S.map = !S.map; S.bidder = null; draw(); scrollTo(0, S.map ? 0 : S.y); }), el('span', 'me', person(SETUP.who)));
  const strip = el('div', 'strip', D.numbers.map(n => {
    const b = button(n.events.includes(S.picked) ? 'lit' : '', [el('small', '', n.label), el('b', '', shownValue(n))], () => { const i = n.events.indexOf(S.picked); if (n.events.length) pick(n.events[(i + 1) % n.events.length]); });
    b.title = n.detail;
    return b;
  }));
  if (S.map) return app.replaceChildren(el('div', 'sticky', top, strip), map());
  const text = filing(), margin = el('aside', 'margin');
  const cards = D.doc.events.filter(e => shown(D.at[e.id][0])).map(e => ({ id: e.id, at: D.at[e.id], node: card(e) }));
  if (S.adding && shown(S.adding.at[0])) cards.push({ id: 'new', at: S.adding.at, node: S.adding.node });
  margin.append(...cards.map(c => c.node));
  app.replaceChildren(el('div', 'sticky', top, strip), toSettle(), remarks(), el('div', 'columns', text, margin), el('footer', '', signOff()));
  const settle = () => place(cards, text, margin);
  settle();
  document.fonts.ready.then(settle);
  const open = margin.querySelector('.open');
  if (open) new ResizeObserver(settle).observe(open);
  scrollTo(0, y);
}

function filing() {
  const marks = new Map();
  for (const e of D.doc.events) {
    const at = D.at[e.id];
    for (let p = at[0]; p <= at[2]; p++) marks.set(p, [...(marks.get(p) || []), { e, from: p === at[0] ? at[1] : 0, to: p === at[2] ? at[3] : Infinity }]);
  }
  const article = el('article', 'text');
  let page = null;
  for (const { i, page: number, text } of FILING.filter(p => shown(p.i))) {
    if (number !== page) article.append(el('div', 'page', (page = number) ? `Page ${number}` : ''));
    article.append(paragraph(i, text, marks.get(i) || []));
  }
  article.onmouseup = () => setTimeout(offerSelection);
  return article;
}
function paragraph(i, text, marks) {
  const node = el('p', text.length < 90 && !marks.length ? 'short' : '');
  node.dataset.p = i;
  const cuts = [...new Set([0, text.length, ...marks.flatMap(m => [m.from, Math.min(m.to, text.length)])])].sort((a, b) => a - b);
  cuts.slice(1).forEach((end, n) => {
    const from = cuts[n], over = marks.filter(m => m.from <= from && m.to >= end).map(m => m.e);
    if (!over.length) return node.append(text.slice(from, end));
    const mark = el('mark', `${over.every(e => D.checks[e.id]) ? 'done' : ''} ${over.some(e => e.id === S.picked) ? 'on' : ''}`, text.slice(from, end));
    mark.dataset.e = over.map(e => e.id).join(' ');
    mark.onclick = () => { if (getSelection().isCollapsed) pick(over[(over.findIndex(e => e.id === S.picked) + 1) % over.length].id, false); };
    node.append(mark);
  });
  return node;
}

// Each card sits beside its passage. The open one keeps its place and the others make room.
function place(cards, text, margin) {
  if (!margin.isConnected) return;
  const list = cards.map(c => ({ node: c.node, top: ((c.id !== 'new' && text.querySelector(`[data-e~="${c.id}"]`)) || text.querySelector(`[data-p="${c.at[0]}"]`)).offsetTop }))
    .sort((a, b) => a.top - b.top);
  const open = Math.max(0, list.findIndex(c => c.node.classList.contains('open')));
  for (let i = open - 1; i >= 0; i--) list[i].top = Math.min(list[i].top, list[i + 1].top - list[i].node.offsetHeight - 5);
  let next = list.length ? list[0].top : 0;
  for (const c of list) { c.top = Math.max(c.top, next); next = c.top + c.node.offsetHeight + 5; c.node.style.top = `${c.top}px`; }
  margin.style.height = `${next}px`;
}

// ── One event ───────────────────────────────────────────────────────────────
function card(e) {
  const open = S.picked === e.id && !S.adding, asks = pointsOn(e.id);
  const head = button('head', [el('span', 'date', when(e)), el('b', '', title(e)), said(e.id).length > 0 && el('span', 'muted small', plural(said(e.id).length, 'comment')), D.checks[e.id] && el('span', 'ok', '✓')], () => pick(open ? null : e.id, false, `[data-card="${e.id}"]`));
  const node = el('div', `card${open ? ' open' : ''}${D.checks[e.id] ? ' done' : ''}${asks.length ? ' asks' : ''}`, head);
  node.dataset.card = e.id;
  if (!open) { if (asks.length) node.append(el('p', 'warn one', asks[0].question || plain(asks[0].message))); return node; }
  node.append(S.editing || el('div', 'body', el('div', 'row acts',
    button('primary', D.checks[e.id] ? 'Next' : 'Right, next', x => x.detail < 2 && next(e)), button('', 'Fix', () => { S.editing = editEvent(e); draw(); }),
    D.checks[e.id] && !D.signed && button('link', 'Not checked after all', reopen(e.id, redraw))), about(e)));
  return node;
}
// A double click counts once, so that nobody ticks an event unseen.
async function next(e) {
  if (!D.checks[e.id] && !await act('check', { item: e.id, on: true })) return;
  const left = toCheck(), after = left.find(x => below(x, e) >= 0 && x.id !== e.id) || left[0];
  if (after) return pick(after.id, true, '.card.open .primary');
  pick(null);
  document.querySelector('footer').scrollIntoView();
}
function about(e) {
  const parts = [], rows = offerRows(e.id);
  for (const row of rows) {
    const [head, why] = standing(row, e.formal);
    const need = row.route && row.still_open.split('; ').find(n => !e[n]);
    const from = need && D.doc.events.slice(0, D.doc.events.indexOf(event(e.id))).reverse().find(x => x.who?.includes(row.bidder) && x[need]);
    parts.push(el('p', '', rows.length > 1 && `${row.name || 'The unnamed'}. `, el('b', '', head), ' ', why, from && [' ', button('link', `Carried from its offer (${when(from)})`, () => pick(from.id))]));
  }
  if (e.who && !title(e).includes(names(e.who))) parts.push(el('p', '', `Bidders: ${names(e.who)}.`));
  for (const w of D.worth.filter(w => w.event === e.id)) parts.push(el('p', '', `What ${w.name} would pay: `, el('b', '', w.value)));
  if (says(e)) parts.push(el('p', '', says(e)));
  if (e.note) parts.push(el('p', 'muted', e.note));
  parts.push(...pointsOn(e.id).map(p => el('div', 'askbox', point(p, redraw))));
  const { section } = SETUP.kinds[e.type];
  parts.push(el('details', 'guide', el('summary', '', `Guide: ${section}`), SETUP.guide[section].split(/\n\n|\n(?=- )/).map(p => el('p', '', p.replaceAll('**', '').replace(/^- /, '')))));
  const feeds = D.numbers.filter(n => n.events.includes(e.id)).map(n => n.label.toLowerCase());
  if (feeds.length) parts.push(el('p', 'muted small', `Counts toward ${feeds.join(', ')}`));
  parts.push(...said(e.id).map(c => remark(c, redraw)), commentBox(e.id, redraw));
  return parts;
}

// ── Comments, on an event or (without an item) on the whole deal ────────────
const said = item => D.comments.filter(c => c.item === item);
const remark = (c, show, about) => el('div', 'remark', el('p', '', c.text), el('small', '', `${person(c.who)}, ${fullDay(c.at)} `, about, about && ' ',
  c.who === SETUP.who && button('link', 'Delete', async () => { if (confirm('Delete this comment?') && await act('uncomment', { id: c.id })) show(); })));
function commentBox(item, show) {
  const key = `${D.deal} ${item}`, text = el('textarea');
  text.rows = 2; text.value = DRAFTS[key] || ''; text.placeholder = item ? 'Comment on this entry' : 'Comment on the whole deal'; text.ariaLabel = text.placeholder;
  const send = button('', 'Add comment', async () => {
    send.disabled = true;
    if (await act('comment', { item, text: text.value })) { delete DRAFTS[key]; show(); } else send.disabled = false;
  });
  send.disabled = !text.value.trim();
  text.oninput = () => { DRAFTS[key] = text.value; send.disabled = !text.value.trim(); };
  return el('div', 'comment', text, send);
}
function remarks() {
  const about = c => { const e = event(c.item); return c.item && (e ? button('link', `on ${title(e)}`, () => pick(e.id)) : 'on an entry since deleted'); };
  return el('section', 'settle', el('h2', '', 'Comments'), D.comments.map(c => remark(c, draw, about(c))), commentBox('', draw));
}

// ── What a person has to settle ─────────────────────────────────────────────
const point = (p, show) => (p.kind === 'question'
  ? [el('p', '', el('b', '', 'To decide: '), p.question), el('p', '', `Suggested: ${p.recommendation}`), button('', 'Settled', async () => { if (await act('check', { item: p.item, on: true })) show(); })]
  : el('p', '', el('b', '', p.kind === 'error' ? 'Error: ' : 'Look again: '), plain(p.message)));
const reopen = (item, show) => async () => { if (await act('check', { item, on: false })) show(); };
function toSettle() {
  if (D.signed) return '';
  const first = toCheck()[0];
  return el('section', 'settle', el('h2', '', 'To settle'),
    D.open.length ? el('ol', '', D.open.map(p => { const e = event(p.events.find(event)); return el('li', '', point(p, draw), e && button('link', `${title(e)}${when(e) && `, ${when(e)}`}`, () => pick(e.id))); }))
      : el('p', '', 'No question, error or warning is open.'),
    D.doc.questions.map((q, i) => D.checks[`q${i}`] && el('p', 'muted', `Settled by ${person(D.checks[`q${i}`])}: ${q.question} `, button('link', 'Open again', reopen(`q${i}`, draw)))),
    el('p', 'muted', D.whole ? 'This deal was drawn at random for the error rate: every entry is to be compared with the filing.' : 'To sign off this deal, compare every entry with the filing. It does not count in the error rate.'),
    first && button('primary', 'Go to the first entry', () => pick(first.id)));
}

const fieldsOf = kind => {
  const { common } = SETUP, { fields } = SETUP.kinds[kind];
  return { who: common.who, date: common.date, ...fields, when: common.when, from: common.from, to: common.to, count: common.count, note: common.note };
};
const KINDS = () => Object.keys(SETUP.kinds).map(k => [k, KIND[k]]);
const editEvent = e => form({
  value: e, kinds: KINDS(), fieldsOf, bidders: D.doc.bidders, saveLabel: 'Save fix',
  preview: record => effect({ do: 'event', event: record }), send: (record, why) => save({ do: 'event', event: record }, why),
  cancel: () => { S.editing = null; draw(); keepInView(); },
  extra: el('div', 'row small', 'Same-day order:', button('', 'Earlier', () => save({ do: 'move', id: e.id, later: false }, '')), button('', 'Later', () => save({ do: 'move', id: e.id, later: true }, ''))),
  remove: async () => {
    const { node } = await effect({ do: 'delete', id: e.id });
    if (confirm(`Delete “${title(e)}”?\n\n${[...node.querySelectorAll('p')].map(p => p.textContent).join('\n')}`)) save({ do: 'delete', id: e.id }, '', { picked: null });
  },
});
const addCard = value => el('div', 'card open', el('div', 'body', el('b', '', 'New event'), el('blockquote', '', value.quote), form({
  value, kinds: KINDS(), fieldsOf, bidders: D.doc.bidders, saveLabel: 'Add event',
  preview: record => effect({ do: 'event', event: record }), send: (record, why) => save({ do: 'event', event: record }, why),
  cancel: () => { S.adding = null; draw(); },
})));

// ── A selected passage becomes a new event, or the open event's quotation ───
const offerButton = button('float', '', () => {});
offerButton.hidden = true;
document.body.append(offerButton);
document.addEventListener('mousedown', x => { if (x.target !== offerButton) offerButton.hidden = true; });
// A finger that selects text releases no mouse button.
let settled;
if (matchMedia('(pointer: coarse)').matches) document.addEventListener('selectionchange', () => { clearTimeout(settled); settled = setTimeout(offerSelection, 400); });
function offerSelection() {
  const s = getSelection();
  const start = s.rangeCount && !s.isCollapsed && (s.getRangeAt(0).startContainer.parentElement?.closest('[data-p]') || s.getRangeAt(0).startContainer.closest?.('[data-p]'));
  if (!start) return;
  const range = s.getRangeAt(0).cloneRange();
  if (!start.contains(range.endContainer)) range.setEndAfter(start.lastChild);  // a quotation stays inside one paragraph
  const quote = range.toString().trim().split(/\s+/).slice(0, 30).join(' ');
  if (quote.split(' ').length < 3) return;
  const i = +start.dataset.p, { page } = FILING.find(p => p.i === i), box = range.getBoundingClientRect();
  const lead = document.createRange();
  lead.setStart(start, 0); lead.setEnd(range.startContainer, range.startOffset);
  const editing = S.editing && event(S.picked);
  offerButton.textContent = editing ? 'Use as this event’s quotation' : 'Add an event from this passage';
  Object.assign(offerButton.style, { left: `${Math.max(8, box.left)}px`, top: `${box.bottom + 6}px` });
  offerButton.hidden = false;
  offerButton.onclick = () => {
    offerButton.hidden = true;
    s.removeAllRanges();
    if (editing) return S.editing.submit({ quote, page });
    S = { ...S, adding: { at: [i], node: addCard({ ...guess(quote, i, lead.toString()), quote, page }) }, picked: null, editing: null };
    draw();
  };
}
// A first guess at what the passage says. The person corrects it in the form.
function guess(quote, i, lead) {
  const earlier = FILING.filter(p => p.i < i && p.i > i - 40).map(p => p.text).join(' '), dates = new RegExp(`(${MONTHS.join('|')}) (\\d{1,2}), (\\d{4})`, 'g');
  const [, month, d, year] = [...`${earlier} ${lead} ${quote}`.matchAll(dates)].pop() || [];
  const date = month && `${year}-${String(MONTHS.indexOf(month) + 1).padStart(2, '0')}-${d.padStart(2, '0')}`;
  const seen = text => D.doc.bidders.map(b => [b.id, text.lastIndexOf(b.name.split(/[/,]/)[0])]).filter(([, at]) => at >= 0).sort((a, b) => b[1] - a[1]);
  const who = (seen(quote).pop() || seen(lead)[0])?.[0], prices = [...quote.matchAll(/\$(\d+(?:\.\d+)?)(?![.,]?\d| (?:million|billion))/g)].map(m => +m[1]);
  const type = /did not submit|withdr|declin|no longer interested|unable to/i.test(quote) ? 'out' : /confidentiality|non-?disclosure/i.test(quote) ? 'enters' : 'offer';
  return { type, ...(date && { date }), ...(who && { who: [who] }), ...(type === 'offer' && prices.length && { price: { low: Math.min(...prices), high: Math.max(...prices) } }),
    ...(type === 'enters' && { how: 'agreement' }) };
}

// ── The bidders on a map: a row each, a column for every day something happened ──
function map() {
  const last = D.sales.at(-1).sale, sale = S.sale ?? last, of = rows => rows.filter(r => r.sale === sale), info = D.sales.find(s => s.sale === sale);
  const marks = [], add = (row, round, date, m) => marks.push({ row, col: `${String(round).padStart(3, '0')} ${date || '~'}`, ...m });
  const LATER = 999, roundOf = row => (row.after_signing ? LATER : row.round);  // what follows the signing stands apart from the final round
  const offers = of(D.offers), named = new Set(offers.map(o => o.bidder).filter(Boolean)), at = id => D.doc.events.indexOf(event(id));
  const signed = offers.find(o => o.route === 'signed'), end = signed?.event;
  for (const e of D.doc.events.filter(e => D.sale_of[e.id] === sale && e.type === 'enters')) {
    const round = end && at(end) < at(e.id) ? LATER : of(D.rounds).filter(r => at(r.event) < at(e.id)).at(-1)?.round || 0;
    const came = { agreement: 'signed', information: 'informed', price: 'came in', team: 'team', returned: 'back' }[e.how];
    if (e.count) add('others', round, e.date || e.from, { e: e.id, text: `${counted(e.count)} ${came}`, cls: 'quiet' });
    else for (const b of (e.who || []).filter(b => named.has(b))) add(b, round, e.date || e.from, { e: e.id, text: came, cls: 'quiet' });
  }
  const spoke = new Set(), stands = {};
  for (const o of offers) {
    const row = o.bidder || 'others', key = `${row} ${roundOf(o)}`, terms = [o.price_low, o.price_high, o.later_max].join();
    const again = o.price_low === null || o.bidder && terms === stands[row] && (!o.after_signing || row === signed.bidder);
    if (o.price_low !== null) stands[row] = terms;
    if (again && spoke.has(key)) continue;  // a price that only repeats the last one is news once a round
    spoke.add(key);
    add(row, roundOf(o), o.date_low || o.date_high, { e: o.event, text: o.route === 'signed' ? `signs ${price(o.price_low, o.price_high)}` : o.bidder ? price(o.price_low, o.price_high) || 'no price' : plural(count(o.count_low, o.count_high), 'offer'),
      cls: o.route === 'signed' ? 'win' : o.formal ? 'formal' : 'offer', tip: standing(o, event(o.event).formal).join(' ') });
  }
  for (const x of of(D.exits)) {
    add(named.has(x.bidder) ? x.bidder : 'others', roundOf(x), x.date_low || x.date_high, { e: x.event, text: named.has(x.bidder) ? x.how : `${count(x.count_low, x.count_high)} ${x.how}`, cls: 'exit', tip: x.name });
  }
  const columns = [...new Set(marks.map(m => m.col))].sort(), winner = signed?.bidder;
  const rows = [...new Set([winner, ...named, marks.some(m => m.row === 'others') && 'others'])].filter(Boolean), without = D.doc.bidders.filter(b => !rows.includes(b.id));
  const edit = id => () => { S = { ...S, bidder: id, picked: null, adding: null }; draw(); };
  const grid = el('div', 'grid'), cell = (row, col, node) => { node.style.gridArea = `${row} / ${col}`; grid.append(node); };
  grid.style.gridTemplateColumns = `max-content repeat(${columns.length}, minmax(max-content, 1fr)) max-content`;
  const rounds = [...new Set(columns.map(c => +c.slice(0, 3)))];
  for (const r of rounds) {
    const cols = columns.map((c, i) => (+c.slice(0, 3) === r ? i + 2 : 0)).filter(Boolean), row = of(D.rounds).find(x => x.round === r), head = el('div', 'round', r === LATER ? 'After signing' : r ? `Round ${r}${row?.final ? ', final' : ''}` : 'Before');
    head.style.gridArea = `1 / ${cols[0]} / 2 / ${cols.at(-1) + 1}`;
    if (row) { head.classList.add('link'); head.onclick = () => pick(row.event); }
    grid.append(head);
  }
  columns.forEach((c, i) => cell(2, i + 2, el('div', `day${i && c.slice(0, 3) !== columns[i - 1].slice(0, 3) ? ' first' : ''}`, c.endsWith('~') ? '' : day(c.slice(4)))));
  cell(2, columns.length + 2, el('div', 'day last', 'would pay'));
  rows.forEach((id, r) => {
    const mine = marks.filter(m => m.row === id), at = mine.map(m => columns.indexOf(m.col)), from = Math.min(...at), to = Math.max(...at), b = D.doc.bidders.find(x => x.id === id);
    cell(r + 3, 1, b ? button('name', [el('span', '', b.name), el('small', '', b.type)], edit(id)) : el('div', 'name', 'Others', el('small', '', 'unnamed or no price')));
    columns.forEach((c, i) => cell(r + 3, i + 2, el('div', `cell${i >= from && i <= to ? ' in' : ''}${i === from ? ' start' : ''}${i === to ? ' end' : ''}${i && c.slice(0, 3) !== columns[i - 1].slice(0, 3) ? ' first' : ''}`,
      mine.filter(m => m.col === c).map(m => { const k = button(`mark ${m.cls}${m.e === S.picked ? ' on' : ''}${D.checks[m.e] ? ' done' : ''}`, m.text, () => pick(m.e)); k.title = m.tip || ''; return k; }))));
    const worth = D.worth.find(w => w.bidder === id && w.sale === sale);
    cell(r + 3, columns.length + 2, el('div', 'worth', id === winner ? `signed at ${price(info.price, info.price_high)}` : worth ? worth.value : ''));
  });
  const legend = el('p', 'legend', ['formal', 'offer'].map(k => [el('span', `mark ${k}`, '20.00'), { formal: 'formal', offer: 'informal' }[k]]),
    el('span', 'grow'), D.sales.length > 1 && D.sales.map(s => button(s.sale === sale ? 'on' : '', `Sale ${s.sale}`, () => { S.sale = s.sale; draw(); })),
    button('link', 'Print or save as PDF', () => print()), button('link', 'Add a bidder', edit('new')));
  return el('section', 'map', S.bidder && bidderForm(), el('div', 'scroll', grid), legend, without.length > 0 && el('p', 'legend', 'Bidders without an offer here:', without.map(b => button('link', b.name, edit(b.id)))));
}
function bidderForm() {
  const b = D.doc.bidders.find(x => x.id === S.bidder) || { name: '', type: 'unknown' };
  const { id, ...fields } = SETUP.bidder.properties, close = () => { S.bidder = null; draw(); };
  return el('div', 'bidder', form({ value: { ...b, type: undefined, kind: b.type }, fieldsOf: () => { const { type, ...rest } = fields; return { name: rest.name, kind: type, ...rest }; }, bidders: [], saveLabel: b.id ? 'Save' : 'Add bidder',
    preview: r => effect({ do: 'bidder', bidder: asBidder(r) }), send: (r, why) => save({ do: 'bidder', bidder: asBidder(r) }, why), cancel: close }));
}
const asBidder = ({ kind, ...rest }) => ({ ...rest, type: kind });

// ── Signing off ─────────────────────────────────────────────────────────────
function signOff() {
  const left = toCheck(), blocks = ['question', 'error', 'warning'].map(k => [D.open.filter(p => p.kind === k).length, k]).filter(([n]) => n).map(([n, k]) => plural(n, k));
  if (left.length) blocks.push(`${plural(left.length, 'entry')} not checked`);
  const sheet = (rows, cls) => el('dl', cls, rows.map(([k, v, more]) => el('div', '', el('dt', '', k), el('dd', '', el('b', '', v), more && el('small', '', more)))));
  const sign = button('primary', `Sign off ${short()}`, async () => { if (await act('sign', {})) draw(); });
  sign.disabled = blocks.length > 0;
  return el('section', 'sign', el('h2', '', 'Sign off'), el('p', 'muted', 'Not part of this check: the advisers, the unit of the prices and the page numbers of the Background section.'), sheet(D.numbers.map(n => [n.label, shownValue(n), n.detail]), 'sheet'),
    D.worth.length > 0 && [el('h3', '', 'What the losers would pay'), sheet(D.worth.map(w => [w.name, w.value]), 'sheet')],
    D.trail.length > 0 && [el('h3', '', 'Changes'), el('ol', 'trail', D.trail.map(t => el('li', '', t.what.replace(/\b[a-z]+_[a-z_]+\b/g, code => `“${words(code)}”`), el('small', '', ` ${person(t.who)}, ${fullDay(t.at)}${t.why ? `. ${t.why}` : ''}`))))],
    D.signed ? el('p', 'ok', `Signed off by ${person(D.signed.who)} on ${fullDay(D.signed.at)}, with ${D.signed.checked} of ${D.signed.events} entries checked. Any change reopens it.`)
      : el('div', 'row', sign, blocks.length > 0 && el('span', '', `Still open: ${blocks.join(', ')}. `, left.length ? button('link', 'Go to the first one', () => pick(left[0].id)) : button('link', 'Go to the list', () => scrollTo(0, 0)))));
}

start();
