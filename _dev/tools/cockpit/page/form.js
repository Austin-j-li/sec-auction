// The form for one event or bidder. Its fields, choices and help come from the ledger's format, so they cannot drift from it.
const NAMES = { low: 'from', high: 'to', due: 'due date', now: 'exclusivity', by: 'who ended it', how: 'how they came in', stock_pct: 'percent in stock', no_price: 'why there is no price',
  repeats: 'repeats its standing price', unasked: 'nobody asked for it', contract: 'came with a contract', can_reprice: 'may still change its price', mixed: 'part cash, part stock',
  part_only: 'only part of the company', demands_sale: 'demands a sale', final: 'final call', public: 'announced', max: 'at most', before: 'bidders before', who: 'bidders',
  seller: 'what the seller did', decides: 'decision', later: 'payable later', words: 'the filing’s words', inferred: 'not reported, but required by the facts', non_us: 'outside the US' };
const RARE = new Set(['from', 'to', 'when', 'total', 'inferred', 'mixed', 'unasked', 'round', 'alternative_to', 'can_reprice', 'approval', 'later', 'no_price', 'note', 'stock_pct', 'public', 'non_us']);

// Returns {node, get}. `get` gives the value, or undefined when the field is empty.
function control(name, spec, value, bidders) {
  const label = NAMES[name] || words(name);
  const wrap = (input, cls = '') => el('label', `field ${cls}`, el('span', '', label), input);
  if (spec.const === true) {
    const box = el('input');
    box.type = 'checkbox';
    box.checked = value === true;
    return { node: el('label', 'tick', box, label), get: () => box.checked || undefined };
  }
  if (spec.enum || spec.type === 'boolean') {
    const options = spec.enum || ['yes', 'no'];
    const menu = el('select', '', ['', ...options].map(o => { const option = el('option', '', o ? words(o) : 'not stated'); option.value = o; return option; }));
    menu.value = typeof value === 'boolean' ? (value ? 'yes' : 'no') : value ?? '';
    return { node: wrap(menu), get: () => (menu.value ? (spec.enum ? menu.value : menu.value === 'yes') : undefined) };
  }
  if (spec.type === 'array') {
    const people = name === 'who' || name === 'before';
    const options = people ? bidders.map(b => [b.id, b.name]) : (spec.items.enum || []).map(o => [o, words(o)]);
    const boxes = options.map(([id, text]) => { const box = el('input'); box.type = 'checkbox'; box.value = id; box.checked = (value || []).includes(id); return el('label', 'tick', box, text); });
    return { node: el('fieldset', 'wide', el('legend', '', label), boxes),
      get: () => { const on = boxes.map(b => b.firstChild).filter(b => b.checked).map(b => b.value); return on.length ? on : undefined; } };
  }
  if (name === 'price' && spec.type === 'object') {
    const { low, high } = value || {}, open = control('or more', { const: true }, low !== undefined && high === undefined);
    const [from, to] = [control('price', { type: 'number' }, low), control('to, if a range', { type: 'number' }, low === high ? undefined : high)];
    return { node: el('div', 'wide pair', from.node, to.node, open.node), get: () => {
      const got = { low: from.get(), high: to.get() ?? (open.get() ? undefined : from.get()) };
      return got.low === undefined && got.high === undefined ? undefined : JSON.parse(JSON.stringify(got));
    } };
  }
  if (spec.type === 'object') {
    const parts = Object.entries(spec.properties).map(([k, s]) => [k, control(k, s, value?.[k], bidders)]);
    return { node: el('fieldset', 'wide pair', el('legend', '', label), parts.map(([, c]) => c.node)),
      get: () => {
        const got = Object.fromEntries(parts.map(([k, c]) => [k, c.get()]).filter(([, v]) => v !== undefined));
        return Object.keys(got).length ? got : undefined;
      } };
  }
  const input = el('input');
  const number = spec.type === 'number' || spec.type === 'integer';
  input.type = spec.format === 'date' ? 'date' : 'text';
  if (number) input.inputMode = 'decimal';
  input.value = value ?? '';
  return { node: wrap(input, name === 'note' || name === 'words' || name === 'terms' ? 'wide' : ''),
    get: () => { const text = input.value.trim(); return !text ? undefined : number && Number.isFinite(+text) ? +text : text; } };
}

// `value` is the record as it stands, `fields` its schema. `send(record, why)` saves and `preview(record)` returns what would change.
function form({ value, fieldsOf, kinds, bidders, preview, send, cancel, remove, saveLabel, extra }) {
  let kind = value.type, controls = {};
  const body = el('div', 'fields'), rare = el('details', 'rare'), effect = el('div'), why = el('input', 'why');
  why.placeholder = 'Why (optional, kept with the change)';
  const read = () => {
    const kept = Object.fromEntries(['id', 'quote', 'page'].filter(k => value[k] !== undefined).map(k => [k, value[k]]));
    if (kinds) kept.type = kind;
    for (const [name, c] of Object.entries(controls)) { const v = c.get(); if (v !== undefined) kept[name] = v; }
    if (kept.date) for (const k of ['when', 'from', 'to']) delete kept[k];
    return kept;
  };
  const save = button('primary', saveLabel, async () => { save.disabled = true; if (!await send(read(), why.value)) save.disabled = false; });
  let timer;
  const look = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const same = value.id && JSON.stringify(sorted(read())) === JSON.stringify(sorted(value));
      if (same) { effect.replaceChildren(); save.disabled = true; return; }
      const result = await preview(read());
      effect.replaceChildren(result.node);
      save.disabled = !result.ok;
    }, 150);
  };
  const build = () => {
    controls = {};
    body.replaceChildren();
    const more = [];
    for (const [name, spec] of Object.entries(fieldsOf(kind))) {
      const { node } = controls[name] = control(name, spec, value[name], bidders);
      if (spec.description) node.title = spec.description;
      if (RARE.has(name) && value[name] === undefined) more.push(node);
      else body.append(node);
    }
    rare.replaceChildren(el('summary', '', 'More fields'), el('div', 'fields', more));
    rare.hidden = !more.length;
    look();
  };
  const menu = kinds && el('select', 'kind', kinds.map(([k, text]) => { const o = el('option', '', text); o.value = k; return o; }));
  if (menu) { menu.value = kind; menu.onchange = () => { kind = menu.value; build(); }; }
  const node = el('div', 'form', menu, body, rare, extra, effect, why,
    el('div', 'row', save, button('', 'Cancel', cancel), remove && button('danger', 'Delete', remove)));
  body.addEventListener('input', look); rare.addEventListener('input', look); body.addEventListener('change', look); rare.addEventListener('change', look);
  build();
  return node;
}
const sorted = x => (Array.isArray(x) ? x.map(sorted) : x && typeof x === 'object' ? Object.fromEntries(Object.keys(x).sort().map(k => [k, sorted(x[k])])) : x);
