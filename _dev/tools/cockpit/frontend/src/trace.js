import { count, text } from './api';

const NAMES = { austin: 'Austin', alex: 'Alex', local: 'Local' };
const INITIALS = { austin: 'AL', alex: 'AG', local: 'LO' };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export const EDIT_KINDS = new Set(__COCKPIT__.editKinds);
export const RUN_KINDS = new Set(__COCKPIT__.runKinds);
export const VERSION_KINDS = new Set(['hide', 'unhide']);
export const DEAL_KINDS = new Set(['deal_added', 'hide_deal', 'unhide_deal', 'deal_review']);
export const INSTRUCTION_KINDS = new Set(__COCKPIT__.instructionKinds);
const COMMENT_KINDS = new Set(__COCKPIT__.commentKinds);
export const KIND_LABELS = {
  ...__COCKPIT__.activity, resolve: 'Resolved', reopen: 'Reopened', comment_edit: 'Comment edited',
  comment_delete: 'Comment deleted', hide: 'Version hidden', unhide: 'Version unhidden', hide_deal: 'Deal hidden',
  unhide_deal: 'Deal unhidden', deal_review: 'Review status', rebase: 'Working copy replaced',
  extraction: 'Run', extraction_failed: 'Run failed', instruction_draft: 'Guide draft',
  instruction_published: 'Guide published', instruction_default: 'Default guide',
};

export function displayName(a) {
  const k = text(a);
  return NAMES[k] || (k ? k[0].toUpperCase() + k.slice(1) : 'Someone');
}

export const initials = a => INITIALS[text(a)] || text(a).slice(0, 2).toUpperCase();
export const knownUser = u => Boolean(u) && u !== 'unknown';

function ts(v) {
  const t = Date.parse(v);
  return Number.isNaN(t) ? 0 : t;
}

const pad = n => String(n).padStart(2, '0');
export const dayLabel = d => `${d.getDate()} ${MONTHS[d.getMonth()]}`;

export function shortTime(v) {
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? text(v) : `${dayLabel(d)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function dateWithYear(v) {
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? text(v) : `${dayLabel(d)} ${d.getFullYear()}`;
}

export function timeRange(start, end) {
  const a = new Date(start);
  const b = new Date(end);
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime()) || b - a < 60000) return shortTime(start);
  return dayLabel(a) === dayLabel(b)
    ? `${shortTime(start)}–${pad(b.getHours())}:${pad(b.getMinutes())}`
    : `${shortTime(start)}–${shortTime(end)}`;
}

export function groupSessions(items, gap = 30 * 60 * 1000) {
  const ordered = [...(items || [])].sort((a, b) => ts(a.at) - ts(b.at) || (a.id ?? 0) - (b.id ?? 0));
  const open = new Map();
  const groups = [];
  for (const item of ordered) {
    let g = open.get(item.actor);
    if (!g || ts(item.at) - ts(g.end) > gap) {
      g = { actor: item.actor, start: item.at, end: item.at, items: [] };
      open.set(item.actor, g);
      groups.push(g);
    }
    g.end = item.at;
    g.items.unshift(item);
  }
  return groups.sort((a, b) => ts(b.end) - ts(a.end));
}

export function tally(items) {
  const edits = items.filter(i => EDIT_KINDS.has(i.kind)).length;
  const comments = items.filter(i => COMMENT_KINDS.has(i.kind)).length;
  const runs = items.filter(i => RUN_KINDS.has(i.kind)).length;
  return { edits, comments, other: items.length - edits - comments - runs, ...(runs ? { runs } : {}) };
}
export const tallyText = ({ runs = 0, edits = 0, comments = 0, other = 0 }) => [
  runs && count(runs, 'run'),
  edits && count(edits, 'edit'),
  comments && count(comments, 'comment'),
  other && `${other} other`,
].filter(Boolean).join(', ');

export function changedByOther(authors, user, seenRevision) {
  if (!knownUser(user) || !authors) return null;
  const since = seenRevision ?? 0;
  let latest = null;
  for (const a of Object.values(authors)) {
    if (a?.actor && a.actor !== user && (a.revision ?? 0) > since && (!latest || a.revision > latest.revision)) {
      latest = a;
    }
  }
  return latest?.actor || null;
}

export function countThreads(threads) {
  const counts = {};
  for (const t of threads || []) {
    const k = t.target?.kind === 'deal' ? 'deal' : text(t.target?.uid);
    (counts[k] ||= { open: 0, resolved: 0 })[t.resolved ? 'resolved' : 'open']++;
  }
  return counts;
}
export const threadContext = t => {
  if (!t?.target_missing) return '';
  const c = text(t.target_context) || 'record removed';
  return c[0].toUpperCase() + c.slice(1);
};
export const threadsFor = (threads, target) => (threads || []).filter(t => {
  const x = t.target || {};
  return target.kind === 'deal'
    ? x.kind === 'deal' || (x.kind === 'row' && t.target_missing)
    : x.kind === target.kind && x.uid === target.uid && (target.kind !== 'row' || !t.target_missing);
});
