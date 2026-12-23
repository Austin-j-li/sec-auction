// The audit page: the filing with its ledger in the margin and the ten numbers on top. The bidders have a map of their own.
const app = document.getElementById('app');
let SETUP, D, FILING, S;
const fresh = () => ({ picked: null, editing: false, adding: null, bidder: null, whole: false, map: false, sale: null });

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
  app.replaceChildren(el('main', 'plain', el('h1', '', 'Deals'), rows.length ? el('table', 'deals', rows.map(r => el('tr', '', el('td', '', link(r)), el('td', '', state(r))))) : el('p', '', 'No ledgers yet.')));
}

// ── What the ledger says ────────────────────────────────────────────────────
const event = id => D.doc.events.find(e => e.id === id);
const names = ids => ids.map(id => D.doc.bidders.find(b => b.id === id)?.name || id).join(', ');
const short = () => D.doc.deal.target.replace(/,? (Inc\.?|Corporation|Corp\.?|Company|Co\.|Limited|Ltd\.?|plc|Incorporated|Holdings,? Inc\.?).*$/i, '');
const offerRows = id => D.offers.filter(o => o.event === id);
const rowOf = e => (e.type === 'round' ? D.rounds.find(r => r.event === e.id) : offerRows(e.id)[0]);
const title = e => headline(e, names, rowOf(e), short());
const matters = e => !SETUP.kinds[e.type].background;
const keys = () => D.doc.events.filter(matters);
// What is left to check, down the page. The ledger's own order sometimes goes back up it.
const spot = e => D.at[e.id] || [Infinity, 0], below = (a, b) => spot(a)[0] - spot(b)[0] || spot(a)[1] - spot(b)[1];
const unchecked = () => keys().filter(e => !D.checks[e.id]).sort(below);
const questionsOn = id => D.doc.questions.map((q, i) => ({ ...q, i })).filter(q => q.events?.includes(id) && !D.checks[`q${q.i}`]);
const shownValue = n => (n.key === 'signed' && n.events.length ? fullDay(n.value) : n.value);
const troubles = id => [...D.errors, ...D.warnings].filter(p => p.where === id).map(p => p.message);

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
  Object.assign(S, { editing: false, adding: null, bidder: null, picked: added?.id ?? S.picked }, then);
  draw();
  keepInView();
  return true;
}

// What a change does to the ten numbers and to what the losers were willing to pay.
async function effect(change) {
  let after;
  try { after = await ask(`preview/${D.deal}`, { change }); } catch (error) { return { ok: false, node: el('p', 'effect bad', error.message) }; }
  if (after.errors.length) {
    const say = m => m.replace(/^\w+(?: \w+)?: /, '').replace(/'(\w+)' is a required property/, (_, f) => `Fill in “${NAMES[f] || words(f)}”.`);
    return { ok: false, node: el('div', 'effect bad', [...new Set(after.errors.map(e => say(e.message)))].slice(0, 3).map(m => el('p', '', m))) };
  }
  const rows = view => [...view.numbers.map(n => [n.label, n.value + (n.key === 'firm' && n.detail ? ` (${n.detail})` : '')]), ...view.worth.map(w => [`${w.name} would pay`, w.value])];
  const old = new Map(rows(D)), lines = rows(after).filter(([k, v]) => old.get(k) !== v).map(([k, v]) => el('p', '', `${k}: `, old.has(k) && el('s', '', old.get(k)), old.has(k) && ' → ', el('b', '', v)));
  const now = new Set(rows(after).map(([k]) => k));
  for (const [k, v] of old) if (!now.has(k)) lines.push(el('p', '', `${k}: `, el('s', '', v), ' → not a loser any more'));
  const warned = after.warnings.filter(w => !D.warnings.some(o => o.message === w.message)).map(w => el('p', 'warn', w.message));
  return { ok: true, node: el('div', `effect${lines.length ? ' hit' : ''}`, lines.length ? lines : el('p', '', 'None of the numbers changes.'), warned) };
}

// ── The page ────────────────────────────────────────────────────────────────
// What was clicked (`held`) stays under the mouse, and the text slides to it.
function pick(id, scroll = true, held = '') {
  const top = () => { const node = held && document.querySelector(held); return node?.offsetParent ? node.getBoundingClientRect().top : NaN; };
  const at = id && D.at[id], y = scrollY, was = top(), sameText = !S.map && (!at || shown(at[0]));
  Object.assign(S, { picked: id, editing: false, adding: null, bidder: null, map: false });
  if (at && !shown(at[0])) S.whole = true;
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
// The whole filing or its Background section, without losing the reader's place.
function toggleWhole() {
  const line = [...document.querySelectorAll('[data-p]')].find(p => p.getBoundingClientRect().bottom > 120), top = line.getBoundingClientRect().top;
  S.whole = !S.whole;
  draw();
  const now = document.querySelector(`[data-p="${line.dataset.p}"]`);
  scrollBy(0, now ? now.getBoundingClientRect().top - top : -scrollY);
}
const shown = i => S.whole || (i >= D.background[0] && i <= D.background[1]);
const checkedCount = () => keys().filter(e => D.checks[e.id]).length;

function draw() {
  const y = scrollY;
  const home = el('a', '', 'Deals');
  home.href = '/';
  const source = el('a', 'muted', D.filed);
  source.href = D.source; source.target = '_blank'; source.rel = 'noreferrer';
  const top = el('header', 'top', home, el('h1', '', short()), source, el('span', 'grow'),
    el('span', '', D.signed ? `Signed off by ${person(D.signed.who)}` : `${checkedCount()} of ${keys().length} events checked`),
    D.trail.length > 0 && button('', 'Undo last change', async () => { if (await act('undo', {})) { S = { ...fresh(), whole: S.whole, map: S.map }; draw(); } }),
    !S.map && button('', S.whole ? 'Background section only' : 'Whole filing', toggleWhole),
    button('', S.map ? 'Back to the filing' : 'Bidder map', () => { if (!S.map) S.y = scrollY; S.map = !S.map; S.bidder = null; draw(); scrollTo(0, S.map ? 0 : S.y); }), el('span', 'me', person(SETUP.who)));
  const strip = el('div', 'strip', D.numbers.map(n => {
    const b = button(n.events.includes(S.picked) ? 'lit' : '', [el('small', '', n.label), el('b', '', shownValue(n))], () => { const i = n.events.indexOf(S.picked); if (n.events.length) pick(n.events[(i + 1) % n.events.length]); });
    b.title = n.detail;
    return b;
  }));
  if (S.map) return app.replaceChildren(el('div', 'sticky', top, strip), map());
  const text = filing(), margin = el('aside', 'margin');
  // Background events stay underlined in the text and open on a click, so that the margin holds only what counts.
  const inMargin = e => matters(e) || e.id === S.picked || troubles(e.id).length || questionsOn(e.id).length;
  const cards = D.doc.events.filter(e => D.at[e.id] && shown(D.at[e.id][0]) && inMargin(e)).map(e => ({ id: e.id, at: D.at[e.id], node: card(e) }));
  if (S.adding) cards.push({ id: 'new', at: S.adding.at, node: addCard() });
  margin.append(...cards.map(c => c.node));
  app.replaceChildren(el('div', 'sticky', top, strip), el('div', 'columns', text, margin), el('footer', '', signOff()));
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
    if (at) for (let p = at[0]; p <= at[2]; p++) marks.set(p, [...(marks.get(p) || []), { e, from: p === at[0] ? at[1] : 0, to: p === at[2] ? at[3] : Infinity }]);
  }
  const article = el('article', 'text');
  article.append(el('p', 'key-note', el('mark', 'key', 'Yellow'), ' sentences feed the ten numbers. ', el('mark', '', 'Underlined'), ' ones are context: open one to see it. “Next” passes over them.'));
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
    const first = over.find(matters) || over[0], mark = el('mark', `${matters(first) ? 'key' : ''} ${over.every(e => D.checks[e.id] || !matters(e)) ? 'done' : ''} ${over.some(e => e.id === S.picked) ? 'on' : ''}`, text.slice(from, end));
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
  const open = S.picked === e.id && !S.adding, asks = [...troubles(e.id), ...questionsOn(e.id).map(q => q.question)];
  const head = button('head', [el('span', 'date', when(e)), el('b', '', title(e)), D.checks[e.id] && el('span', 'ok', '✓')], () => pick(open ? null : e.id, false, `[data-card="${e.id}"]`));
  const node = el('div', `card${open ? ' open' : ''}${D.checks[e.id] ? ' done' : ''}${asks.length ? ' asks' : ''}`, head);
  node.dataset.card = e.id;
  if (!open) { if (asks.length) node.append(el('p', 'warn one', asks[0])); return node; }
  node.append(S.editing ? editEvent(e) : el('div', 'body', el('div', 'row acts',
    button('primary', D.checks[e.id] ? 'Next' : 'Right, next', x => x.detail < 2 && next(e)), button('', 'Fix', () => { S.editing = true; draw(); })), about(e)));
  return node;
}
// A double click counts once, so that nobody ticks an event unseen.
async function next(e) {
  if (!D.checks[e.id] && !await act('check', { item: e.id, on: true })) return;
  const left = unchecked(), after = left.find(x => below(x, e) >= 0 && x.id !== e.id) || left[0];
  if (after) return pick(after.id, true, '.card.open .primary');
  pick(null);
  document.querySelector('footer').scrollIntoView();
}
function about(e) {
  const parts = [];
  for (const row of offerRows(e.id)) {
    const [head, why] = standing(row);
    const need = row.formal === 1 && !row.firm && row.still_needs.split('; ').find(n => n !== 'can_reprice' && !e[n]);
    const from = need && D.doc.events.slice(0, D.doc.events.indexOf(event(e.id))).reverse().find(x => x.who?.includes(row.bidder) && x[need] === 'needed');
    parts.push(el('p', '', el('b', '', head), ' ', why, from && [' ', button('link', `Carried from its ${when(from)} offer`, () => pick(from.id))]));
  }
  const said = Object.entries(e).filter(([k, v]) => k in SETUP.kinds[e.type].fields && v !== true && !['price', 'later', 'stock_pct', 'name', 'by', 'decides', 'seller', 'how', 'now', 'before'].includes(k));
  if (e.stock_pct !== undefined) parts.push(el('p', '', { 0: 'All cash.', 100: 'All stock.' }[e.stock_pct] || `${e.stock_pct}% in stock.`));
  if (e.later) parts.push(el('p', '', `Payable later: ${e.later.terms}`));
  if (said.length) parts.push(el('p', 'said', said.map(([k, v]) => `${NAMES[k] || words(k)}: ${Array.isArray(v) ? v.map(words).join(', ') : words(String(v))}`).join('. ') + '.'));
  for (const x of D.exits.filter(x => x.event === e.id)) {
    const who = x.name || plural(count(x.count_low, x.count_high), 'unnamed bidder'), worth = D.worth.find(w => w.event === e.id && w.bidder === x.bidder);
    parts.push(el('p', '', el('b', '', `${who} ${{ bidder: 'left', seller: x.count_low === 1 && x.count_high === 1 ? 'was cut' : 'were cut', silent: 'fell silent' }[x.ended_by]}${x.reported ? '.' : ', the program concludes.'}`), worth && ` It would pay ${worth.value}.`));
  }
  if (e.note) parts.push(el('p', 'muted', e.note));
  parts.push(...troubles(e.id).map(m => el('p', 'askbox', m)), ...questionsOn(e.id).map(question));
  const { section } = SETUP.kinds[e.type];
  parts.push(el('details', 'guide', el('summary', '', `Guide: ${section}`), SETUP.guide[section].split(/\n\n|\n(?=- )/).map(p => el('p', '', p.replaceAll('**', '').replace(/^- /, '')))));
  const feeds = D.numbers.filter(n => n.events.includes(e.id)).map(n => n.label.toLowerCase());
  if (feeds.length) parts.push(el('p', 'muted small', `Counts toward ${feeds.join(', ')}`));
  return parts;
}
const question = q => el('div', 'askbox', el('p', '', el('b', '', 'The reader asks: '), q.question), el('p', '', `It chose: ${q.recommendation}`), el('p', 'small', `Would change: ${q.changes}`),
  button('', 'Settled', async () => { if (await act('check', { item: `q${q.i}`, on: true })) draw(); }));

const fieldsOf = kind => {
  const { common } = SETUP, { fields } = SETUP.kinds[kind];
  return { who: common.who, date: common.date, ...fields, when: common.when, from: common.from, to: common.to, total: common.total, note: common.note, inferred: common.inferred };
};
const KINDS = () => Object.keys(SETUP.kinds).map(k => [k, KIND[k]]);
const editEvent = e => form({
  value: e, kinds: KINDS(), fieldsOf, bidders: D.doc.bidders, saveLabel: 'Save fix',
  preview: record => effect({ do: 'event', event: record }), send: (record, why) => save({ do: 'event', event: record }, why),
  cancel: () => { S.editing = false; draw(); keepInView(); },
  extra: el('div', 'row small', 'Same-day order:', button('', 'Earlier', () => save({ do: 'move', id: e.id, later: false }, '')), button('', 'Later', () => save({ do: 'move', id: e.id, later: true }, ''))),
  remove: async () => {
    const { node } = await effect({ do: 'delete', id: e.id });
    if (confirm(`Delete “${title(e)}”?\n\n${[...node.querySelectorAll('p')].map(p => p.textContent).join('\n')}`)) save({ do: 'delete', id: e.id }, '', { picked: null });
  },
});
const addCard = () => el('div', 'card open', el('div', 'body', el('b', '', 'New event'), el('blockquote', '', S.adding.event.quote), form({
  value: S.adding.event, kinds: KINDS(), fieldsOf, bidders: D.doc.bidders, saveLabel: 'Add event',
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
    if (editing) return save({ do: 'event', event: { ...editing, quote, page } }, 'New quotation');
    S = { ...S, adding: { at: [i], event: { ...guess(quote, i, lead.toString()), quote, page } }, picked: null, editing: false };
    draw();
  };
}
// A first guess at what the passage says. The person corrects it in the form.
function guess(quote, i, lead) {
  const earlier = FILING.filter(p => p.i < i && p.i > i - 40).map(p => p.text).join(' '), dates = new RegExp(`(${MONTHS.join('|')}) (\\d{1,2}), (\\d{4})`, 'g');
  const [, month, d, year] = [...`${earlier} ${lead} ${quote}`.matchAll(dates)].pop() || [];
  const date = month && `${year}-${String(MONTHS.indexOf(month) + 1).padStart(2, '0')}-${d.padStart(2, '0')}`;
  const seen = text => D.doc.bidders.map(b => [b.id, text.lastIndexOf(b.name.split(/[/,]/)[0])]).filter(([, at]) => at >= 0).sort((a, b) => b[1] - a[1]);
  const who = (seen(quote).pop() || seen(lead)[0])?.[0], prices = [...quote.matchAll(/\$(\d+(?:\.\d+)?)(?! (?:million|billion))/g)].map(m => +m[1]);
  const type = /did not submit|withdr|declin|no longer interested|unable to/i.test(quote) ? 'leaves' : /confidentiality|non-?disclosure/i.test(quote) ? 'enters' : prices.length ? 'offer' : 'other';
  return { type, ...(date && { date }), ...(who && type !== 'other' && { who: [who] }), ...(type === 'offer' && { price: { low: Math.min(...prices), high: Math.max(...prices) } }),
    ...(type === 'leaves' && { by: 'bidder' }), ...(type === 'enters' && { how: 'agreement' }) };
}

// ── The bidders on a map: a row each, a column for every day something happened ──
function map() {
  const last = D.sales.at(-1).sale, sale = S.sale ?? last, of = rows => rows.filter(r => r.sale === sale), info = D.sales.find(s => s.sale === sale);
  const marks = [], add = (row, round, date, m) => marks.push({ row, col: `${String(round).padStart(3, '0')} ${date || '~'}`, ...m });
  const offers = of(D.offers).filter(o => !o.after_signing), named = new Set(offers.map(o => o.bidder).filter(Boolean));
  for (const e of D.doc.events.filter(e => D.sale_of[e.id] === sale && e.type === 'enters')) {
    const round = of(D.rounds).filter(r => D.doc.events.indexOf(event(r.event)) < D.doc.events.indexOf(e)).at(-1)?.round || 0, came = e.how === 'agreement' ? 'signed' : 'informed';
    if (e.total) add('others', round, e.date || e.from, { e: e.id, text: `${count(e.total.low, e.total.high)} ${came}`, cls: 'quiet' });
    else for (const b of e.who.filter(b => named.has(b))) add(b, round, e.date || e.from, { e: e.id, text: came, cls: 'quiet' });
  }
  const spoke = new Set();
  for (const o of offers) {
    const row = o.bidder || 'others', key = `${row} ${o.round}`;
    if (o.repeats && spoke.has(key)) continue;  // a repeated price is news once a round
    spoke.add(key);
    add(row, o.round, o.date_low || o.date_high, { e: o.event, text: o.signed ? `signs ${price(o.price_low, o.price_high)}` : o.bidder ? price(o.price_low, o.price_high) || 'no price' : plural(count(o.count_low, o.count_high), 'offer'),
      cls: o.signed ? 'win' : o.firm ? 'firm' : o.formal ? 'formal' : 'offer', tip: standing(o).join(' ') });
  }
  for (const x of of(D.exits)) {
    const end = { bidder: 'left', seller: 'cut', silent: 'silent' }[x.ended_by];
    add(named.has(x.bidder) ? x.bidder : 'others', x.round, x.date_low || x.date_high, { e: x.event, text: named.has(x.bidder) ? end : `${count(x.count_low, x.count_high)} ${end}`, cls: 'exit', tip: x.name });
  }
  const columns = [...new Set(marks.map(m => m.col))].sort(), order = ['winner', ...new Set(offers.map(o => o.bidder).filter(Boolean))];
  const winner = offers.find(o => o.signed)?.bidder, rows = [winner, ...order.slice(1).filter(b => b !== winner), marks.some(m => m.row === 'others') && 'others'].filter(Boolean);
  const grid = el('div', 'grid'), cell = (row, col, node) => { node.style.gridArea = `${row} / ${col}`; grid.append(node); };
  grid.style.gridTemplateColumns = `max-content repeat(${columns.length}, minmax(max-content, 1fr)) max-content`;
  const rounds = [...new Set(columns.map(c => +c.slice(0, 3)))];
  for (const r of rounds) {
    const cols = columns.map((c, i) => (+c.slice(0, 3) === r ? i + 2 : 0)).filter(Boolean), row = of(D.rounds).find(x => x.round === r), head = el('div', 'round', r ? `Round ${r}${row?.final ? ', final' : ''}` : 'Before');
    head.style.gridArea = `1 / ${cols[0]} / 2 / ${cols.at(-1) + 1}`;
    if (row) { head.classList.add('link'); head.onclick = () => pick(row.event); }
    grid.append(head);
  }
  columns.forEach((c, i) => cell(2, i + 2, el('div', `day${i && c.slice(0, 3) !== columns[i - 1].slice(0, 3) ? ' first' : ''}`, c.endsWith('~') ? '' : day(c.slice(4)))));
  cell(2, columns.length + 2, el('div', 'day last', 'would pay'));
  rows.forEach((id, r) => {
    const mine = marks.filter(m => m.row === id), at = mine.map(m => columns.indexOf(m.col)), from = Math.min(...at), to = Math.max(...at), b = D.doc.bidders.find(x => x.id === id);
    cell(r + 3, 1, b ? button('name', [el('span', '', b.name), el('small', '', b.type)], () => { S = { ...S, bidder: id, picked: null, adding: null }; draw(); }) : el('div', 'name', 'Others', el('small', '', 'unnamed or no price')));
    columns.forEach((c, i) => cell(r + 3, i + 2, el('div', `cell${i >= from && i <= to ? ' in' : ''}${i === from ? ' start' : ''}${i === to ? ' end' : ''}${i && c.slice(0, 3) !== columns[i - 1].slice(0, 3) ? ' first' : ''}`,
      mine.filter(m => m.col === c).map(m => { const k = button(`mark ${m.cls}${m.e === S.picked ? ' on' : ''}${D.checks[m.e] ? ' done' : ''}`, m.text, () => pick(m.e)); k.title = m.tip || ''; return k; }))));
    const worth = D.worth.find(w => w.bidder === id && w.sale === sale);
    cell(r + 3, columns.length + 2, el('div', 'worth', id === winner ? `paid ${price(info.price, info.price)}` : worth ? worth.value : ''));
  });
  const legend = el('p', 'legend', ['firm', 'formal', 'offer'].map(k => [el('span', `mark ${k}`, '20.00'), { firm: 'firm', formal: 'formal, not firm', offer: 'not formal' }[k]]),
    el('span', 'grow'), D.sales.length > 1 && D.sales.map(s => button(s.sale === sale ? 'on' : '', `Sale ${s.sale}`, () => { S.sale = s.sale; draw(); })),
    button('link', 'Print or save as PDF', () => print()), button('link', 'Add a bidder', () => { S = { ...S, bidder: 'new', picked: null, adding: null }; draw(); }));
  return el('section', 'map', S.bidder && bidderForm(), el('div', 'scroll', grid), legend);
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
  const left = unchecked(), open = D.doc.questions.map((q, i) => ({ ...q, i })).filter(q => !D.checks[`q${q.i}`]);
  const sheet = (rows, cls) => el('dl', cls, rows.map(([k, v, more]) => el('div', '', el('dt', '', k), el('dd', '', el('b', '', v), more && el('small', '', more)))));
  const sign = button('primary', left.length ? `Sign off with ${left.length} events unchecked` : `Sign off ${short()}`, async () => { if (await act('sign', {})) draw(); });
  sign.disabled = open.length > 0 || D.errors.length > 0;
  return el('section', 'sign', el('h2', '', 'Sign off'), sheet(D.numbers.map(n => [n.label, shownValue(n), n.detail]), 'sheet'),
    D.worth.length > 0 && [el('h3', '', 'What the losers would pay'), sheet(D.worth.map(w => [w.name, w.value]), 'sheet')],
    open.map(question),
    D.trail.length > 0 && [el('h3', '', 'Changes'), el('ol', 'trail', D.trail.map(t => el('li', '', t.what, el('small', '', ` ${person(t.who)}, ${fullDay(t.at)}${t.why ? `. ${t.why}` : ''}`))))],
    D.signed ? el('p', 'ok', `Signed off by ${person(D.signed.who)} on ${fullDay(D.signed.at)}, with ${D.signed.checked} of ${D.signed.events} events checked. Any change reopens it.`)
      : [left.length > 0 && el('p', '', `${plural(left.length, 'event')} behind these numbers not checked yet. `, button('link', 'Go to the next one', () => pick(left[0].id))), sign, open.length > 0 && el('small', '', ' Settle the reader’s questions first.')]);
}

start();
