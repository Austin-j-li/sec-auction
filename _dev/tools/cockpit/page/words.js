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
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const words = text => text.replaceAll('_', ' ');

const KIND = {
  approach: 'Approach', activist: 'Activist', decision: 'Board decision', enters: 'Bidders come in', teams_up: 'Bidders join or split', round: 'New round',
  deadline: 'Deadline', offer: 'Offer', limit: 'Names a limit', negotiating: 'Contract talks', exclusivity: 'Exclusivity', still_in: 'Kept in', leaves: 'Bidder leaves',
  signed: 'Agreement signed', amended: 'Agreement amended', announced: 'Deal announced', terminated: 'Agreement ended', other: 'Background',
};

// One line for an event. `say(ids)` gives bidders' names and `row` is the program's row for an offer.
function headline(e, say, row, target) {
  const total = e.total ? count(e.total.low, e.total.high) : '';
  const who = e.who ? say(e.who) : total ? plural(total, 'bidder') : 'Someone';
  const all = total && e.who ? `${total} bidders, among them ${who},` : who;
  switch (e.type) {
    case 'approach': return e.by === 'seller' ? `${target} contacted ${e.who ? who : 'possible buyers'}` : `${who} raised a sale`;
    case 'activist': return `${e.name} ${e.demands_sale ? 'demanded a sale' : 'pressed the company'}`;
    case 'decision': return { sell: 'The board decided to seek a sale', explore: 'The board decided to review its options', stop: 'The attempt to sell ended' }[e.decides];
    case 'enters': return `${all} ${e.how === 'agreement' ? `signed ${total || e.who?.length > 1 ? 'confidentiality agreements' : 'a confidentiality agreement'}` : 'received confidential information'}`;
    case 'teams_up': return `${say(e.before)} became ${who}`;
    case 'round': return `Round ${row?.round ?? ''} opened${e.final ? ', the final call' : ''}${total || e.who ? `: ${total || e.who.length} asked` : ''}`;
    case 'deadline': return { set: 'Offers due', moved: 'Due date moved to', enforced: 'Held to the due date', took_late: 'Accepted late offers', let_pass: 'Let the due date pass' }[e.seller]
      + (e.due && ['set', 'moved'].includes(e.seller) ? ` ${day(e.due)}` : '');
    case 'offer': return !e.price && !e.repeats ? `${all} made an offer without a price`
      : `${all} ${e.repeats ? 'repeated' : 'offered'} ${price(row?.price_low ?? e.price?.low, row?.price_high ?? e.price?.high)}${e.later ? ' plus a later payment' : ''}`;
    case 'limit': return `${who} ${e.limit ? `would pay at most ${e.limit.toFixed(2)}` : `declined ${e.refused?.toFixed(2) ?? 'a price'}`}`;
    case 'negotiating': return `${target} negotiated the contract with ${who}`;
    case 'exclusivity': return e.now === 'granted' ? `${who} got exclusivity` : `${who}’s exclusivity ended`;
    case 'still_in': return `${target} kept ${who} in`;
    case 'leaves': return `${all} ${e.by === 'seller' ? `was cut by ${target}`.replace('was', total || e.who?.length > 1 ? 'were' : 'was') : 'left'}`;
    case 'signed': return `${who} signed at ${price(row?.price_low, row?.price_high) || 'an unstated price'}`;
    case 'announced': return 'The deal was announced';
    case 'other': return (e.note || 'Background').split(/(?<=[a-z\d]{2}\.) /)[0];
    default: return KIND[e.type];
  }
}

const WHY_FORMAL = { contract: 'it came with a contract', 'final call': 'it answered the final call', 'contract under negotiation': 'the contract was being negotiated', signed: 'it is the signed price' };
function standing(row) {
  if (!row.formal) {
    return ['Not formal.', row.price_low == null ? 'It has no price.' : row.price_low !== row.price_high ? 'A range gives the seller no price to accept.'
      : 'No contract came with it, and it answered no final call.'];
  }
  const why = `${WHY_FORMAL[row.why_formal] || row.why_formal}`;
  return row.firm ? ['Formal and firm:', `${why}, and nothing is left that the bidder could walk away on.`]
    : ['Formal, not firm:', `${why}, but the bidder still ${row.still_needs === 'can_reprice' ? 'may change its price' : `needs ${words(row.still_needs).replaceAll(';', ' and').replace('can reprice', 'freedom to reprice')}`}.`];
}
