// The ledger in plain words, and the small helpers every part of the page uses.
const el = (tag, cls, ...kids) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...kids.flat(3).filter(k => k != null && k !== false).map(k => (k.nodeType ? k : String(k))));
  return node;
};
const button = (cls, label, act) => {
  const node = el('button', cls, label);
  node.type = 'button';
  node.onclick = act;
  return node;
};
const MONTHS = 'January February March April May June July August September October November December'.split(' ');
const day = iso => { const [, m, d] = iso.split('-').map(Number); return `${d} ${MONTHS[m - 1].slice(0, 3)}`; };
const fullDay = stamp => `${day(stamp.slice(0, 10))} ${stamp.slice(0, 4)}`;  // also of a time
const person = name => name[0].toUpperCase() + name.slice(1);
const when = e => (e.date ? day(e.date) : e.when || '');
const price = (low, high) => (low == null && high == null ? '' : high == null ? `${low.toFixed(2)}+` : low == null ? `up to ${high.toFixed(2)}`
  : low === high ? low.toFixed(2) : `${low.toFixed(2)}–${high.toFixed(2)}`);
const count = (low, high) => (low == null ? 'an unknown number' : low === high ? `${low}` : high == null ? `${low} or more` : `${low} to ${high}`);
const plural = (n, word) => `${n} ${n === 1 ? word : `${word.replace(/y$/, 'ie')}s`}`;
// The format's own answers in plain words. The others say it themselves.
const PLAIN = {
  agreement: 'signed a confidentiality agreement', information: 'got confidential information', returned: 'came back', team: 'formed a team',
  interest: 'raised a sale', review: 'only reviewed its options', sale: 'decided to seek a sale', enforced: 'held to it', ignored: 'let it pass',
  final_call: 'an answer to the call for final offers', contract_talks: 'the price on which the contract was being settled',
  substantial: 'substantial work left', confirmatory: 'only confirmatory work left', done: 'finished', open: 'not yet secured',
  left: 'left on its own', cut: 'cut by the seller', had_chance: 'had a chance to raise', no_chance: 'had no chance to raise',
  below_market: 'worth less to it than the market price', below_offer: 'could no longer support its earlier offer', at_offer: 'would not go above its earlier offer', part_only: 'wanted only a part',
};
const words = text => PLAIN[text] || text.replaceAll('_', ' ');

const KIND = {
  start: 'First step', contacts: 'Buyers contacted', enters: 'Bidders come in', round: 'New round', deadline: 'Deadline', offer: 'Offer',
  exclusivity: 'Exclusivity', out: 'Bidder is out', signed: 'Agreement signed', announced: 'Deal announced', ended: 'Sale ended',
};
const counted = c => (c ? count(c.n, c.or_more ? null : c.up_to ?? c.n) : '');

// One line for an event. `say(ids)` gives bidders' names and `row` is the program's row for a round, an offer or a signing.
function headline(e, say, row, target) {
  const total = counted(e.count), many = total ? total !== '1' : e.who?.length > 1;
  const who = e.who ? say(e.who) : total ? `${total} ${many ? 'bidders' : 'bidder'}` : 'Someone';
  const all = e.who && (e.count?.or_more || (e.count?.up_to ?? e.count?.n) > e.who.length) ? `${total} bidders, among them ${who},` : who;
  switch (e.type) {
    case 'start': return e.by === 'activist' ? `${e.name || 'An activist'} ${e.step === 'review' ? 'pressed the company' : 'demanded a sale'}`
      : `${e.by === 'bidder' ? who : e.step === 'interest' ? target : 'The board'} ${{ review: 'reviewed its options', sale: 'decided to seek a sale', interest: 'raised a sale' }[e.step]}`;
    case 'contacts': return `${target} was in contact with ${total} possible ${many ? 'buyers' : 'buyer'}`;
    case 'enters': return e.how === 'team' ? `${[e.members && say(e.members), e.members_unnamed && plural(e.members_unnamed, 'unnamed bidder')].filter(Boolean).join(' and ') || 'Bidders'} became ${who}`
      : `${all} ${{ agreement: `signed ${many ? 'confidentiality agreements' : 'a confidentiality agreement'}`, information: 'received confidential information', price: 'came in by naming a price', returned: 'came back' }[e.how]}`;
    case 'round': return `${row ? `Round ${row.round}` : 'A round after signing'} opened${e.final ? ', the final one' : ''}${total || e.who ? `: ${total || e.who.length} asked` : ''}`;
    case 'deadline': return { set: 'Offers due', extended: 'Due date moved to', enforced: 'Held to the due date', ignored: 'Let the due date pass' }[e.what]
      + (e.due && ['set', 'extended'].includes(e.what) ? ` ${day(e.due)}` : '');
    case 'offer': return e.price ? `${all} offered ${price(e.price.low, e.price.high)}${e.later ? ' plus a later payment' : ''}` : `${all} made an offer without a price`;
    case 'exclusivity': return `${who} got exclusivity`;
    case 'out': return `${all} ${{ left: 'left', cut: `${many ? 'were' : 'was'} cut by ${target}`, silent: 'fell silent' }[e.how]}`;
    case 'signed': return `${who} signed ${row?.after_signing ? 'changed terms ' : ''}at ${price(row?.price_low, row?.price_high) || 'an unstated price'}`;
    case 'announced': return 'The deal was announced';
    default: return KIND[e.type];
  }
}

// What else an event says, a sentence for each field.
const SAYS = {
  count: c => ['strategic', 'financial'].filter(k => c[k] !== undefined).map(k => `${c[k]} ${k}`).join(', '),
  when: (v, e) => e.date && `In the filing’s words: ${v}`, from: v => `Not before ${fullDay(v)}`, to: v => `Not after ${fullDay(v)}`,
  due: (v, e) => !['set', 'extended'].includes(e.what) && `Offers due ${fullDay(v)}`, public: v => `Became public on ${fullDay(v)}`,
  price: p => p.low && p.high && p.low !== p.high && 'The price is a range', contract: () => 'A draft contract came with it', no_price: v => `No price per share: ${v}`,
  later: v => `Payable later: ${v.terms}${v.max ? ` At most ${v.max.toFixed(2)} per share` : ''}`, payment: v => `Paid in ${{ cash: 'cash', stock: 'stock', mixed: 'cash and stock' }[v]}`,
  diligence: v => `Study of the company: ${words(v)}`, financing: v => `Money: ${words(v)}`, conditions: v => `It also asked for or depended on: ${v.join(', ')}`,
  second: v => `Could also be read as ${words(v)}`, chance_to_raise: v => `It ${words(v)}`, reason: v => v !== 'other' && `Reason given: ${words(v)}`,
  limit: v => `The most it said it would pay, or the price it refused: ${v.toFixed(2)}`, part_only: () => 'Only a part of the company was sold',
};
const says = e => Object.keys(SAYS).filter(k => e[k] !== undefined).map(k => SAYS[k](e[k], e)).filter(Boolean).map(line => `${line.replace(/\.$/, '')}.`).join(' ');

// Whether an offer is formal, and why. `row` is the program's row and `said` what the reader recorded.
function standing(row, said) {
  const why = row.route === 'signed' ? 'it is the signed price' : !said ? 'it repeats a formal price' : { final_call: 'it answered the call for final offers', contract_talks: 'the contract was being settled on this price' }[row.route];
  if (!row.route) return ['Informal:', 'it answered no call for final offers, and no contract was being settled on it.'];
  const open = row.still_open && ` The bidder still had to ${row.still_open.replace('diligence', 'study the company').replace('financing', 'find the money').replace('; ', ' and ')}.`;
  return row.formal ? ['Formal:', `${why}.${open}`] : ['Informal:', `${why}, but it names no ${row.price_high == null ? 'price' : 'lowest price'}.${open}`];
}
