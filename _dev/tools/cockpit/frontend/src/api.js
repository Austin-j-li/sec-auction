import { dayLabel, displayName } from './trace';

export async function json(path, options = {}) {
  const response = await fetch(path, {
    cache: 'no-store',
    headers: { Accept: 'application/json', ...options.headers },
    ...options,
  });
  let body = null;
  try {
    body = await response.json();
  } catch {
    // Ignore non-JSON error responses; fall back to status text below.
  }
  if (!response.ok) {
    const err = new Error(body?.error || `${response.status} ${response.statusText}`);
    err.status = response.status;
    throw err;
  }
  return body;
}

const writeHeaders = s => ({ 'Content-Type': 'application/json', 'X-Cockpit-CSRF': s.csrf_token });
const send = (path, s, payload) => json(path, { method: 'POST', headers: writeHeaders(s), body: JSON.stringify(payload) });

async function post(path, session, payload) {
  const sent = session.csrf_token;
  try {
    return await send(path, session, payload);
  } catch (err) {
    if (err.status !== 403 || err.message !== 'write authorization failed') throw err;
    const fresh = await json('/api/session').catch(() => null);
    if (!fresh?.csrf_token || fresh.user !== session.user || fresh.csrf_token === sent) throw err;
    session.csrf_token = fresh.csrf_token;
    return send(path, session, payload);
  }
}

const dealUrl = (slug, rest) => `/api/deal/${encodeURIComponent(slug)}/${rest}`;

export const saveDeal = (slug, s, body) => post(dealUrl(slug, 'edit'), s, body);
export const askConversation = slug => json(dealUrl(slug, 'ask'));
export const askAstra = (slug, s, body) => post(dealUrl(slug, 'ask'), s, body);
export const commentAction = (slug, s, body) => post(dealUrl(slug, 'comments'), s, body);
export const setDealReview = (slug, s, status, { revision, review_sha256 }) =>
  post(dealUrl(slug, 'review'), s, { status, revision, review_sha256 });
export const markSeen = (slug, s, activity_id) => post(dealUrl(slug, 'seen'), s, { activity_id });
export function markSeenOnLeave(slug, s, activity_id) {
  try {
    return fetch(dealUrl(slug, 'seen'), {
      method: 'POST',
      keepalive: true,
      headers: writeHeaders(s),
      body: JSON.stringify({ activity_id }),
    }).catch(() => {});
  } catch {
    return Promise.resolve();
  }
}
export const accountAction = (s, provider, body) => post(`/api/account/${provider}`, s, body);
export const jobAction = (slug, s, body) => post(dealUrl(slug, 'jobs'), s, body);
export const versionAction = (slug, s, body) => post(dealUrl(slug, 'versions'), s, body);
export const dealsAction = (s, body) => post('/api/deals', s, body);
export const dealVisibility = (slug, s, action) => post(`/api/deals/${encodeURIComponent(slug)}/visibility`, s, { action });
export const instructionsAction = (s, body) => post('/api/instructions', s, body);
export const instructionPath = (id, seq = null) => `/api/instructions/${encodeURIComponent(id)}${seq != null ? `?seq=${encodeURIComponent(seq)}` : ''}`;
export const compareQuery = (slug, from, to) => `${dealUrl(slug, 'compare')}?${new URLSearchParams({ from, to })}`;
export const activityQuery = ({ actor = '', slug = '', kind = '', before = '', limit = 100 } = {}) =>
  `/api/activity?${new URLSearchParams(Object.entries({ actor, slug, kind, before, limit }).filter(([, v]) => v !== '' && v != null))}`;

export const text = value => (value == null ? '' : String(value));
export const count = (n, singular, plural = `${singular}s`) => `${n} ${n === 1 ? singular : plural}`;
export const sectionItems = (deal, section) => (Array.isArray(deal?.doc?.[section]) ? deal.doc[section] : []);
export const plainClick = e => e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;

export function exportLinks(slug, version) {
  const base = `/api/deal/${encodeURIComponent(slug)}/export?version=${encodeURIComponent(version)}`;
  const subject = /^rev:\d+$/.test(version)
    ? `Revision ${version.slice(4)}`
    : version === 'working'
      ? 'Working copy'
      : `Version ${version}`;
  return {
    json: { href: `${base}&format=json`, title: `${subject} as the original ledger JSON` },
    xlsx: {
      href: `${base}&format=xlsx`,
      title: `${subject} as a read-only Excel audit workbook (projected from JSON with EDGAR Source sheet)`,
    },
  };
}

// Deal / seed / review helpers
const SLUG_RE = new RegExp(__COCKPIT__.slug);
export const validSlug = v => SLUG_RE.test(v || '') && v.length <= 60;
export const validName = v => Boolean((v || '').trim()) && v.trim().length <= 120;
export const LOOKUP_ACTIVE = new Set(__COCKPIT__.lookup);
const REVIEW_LABELS = __COCKPIT__.reviews;
export const REVIEW_STATUSES = Object.entries(REVIEW_LABELS);

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  return bytes < 1048576 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
}

export function seedReview(status) {
  const v = (status || '').trim();
  return !v || v === 'ok' ? '' : v.replace(/^review:\s*/, '');
}

export const seedAction = row => (row?.in_cockpit ? 'open' : row?.index_url ? 'lookup' : 'paste');

export function listedDeals(deals, showHidden = false) {
  const all = deals || [];
  const hiddenCount = all.filter(d => d.hidden).length;
  return { rows: showHidden ? all : all.filter(d => !d.hidden), hiddenCount, visible: all.length - hiddenCount };
}

export function hiddenLine(item) {
  if (!item?.hidden) return '';
  const d = new Date(item.hidden_at || NaN);
  return `Hidden by ${displayName(item.hidden_by)}${Number.isNaN(d.getTime()) ? '' : ` on ${dayLabel(d)}`}`;
}

export function reviewText(review) {
  if (!review) return '';
  const label = REVIEW_LABELS[review.status] || review.status;
  if (review.outdated) return `${label} · verify earlier approval`;
  if (review.edited_since) return `${label} · changed since review`;
  return label;
}

export function reviewByline(review) {
  if (!review?.actor) return '';
  const d = new Date(review.at || NaN);
  const past = review.outdated || (review.revision != null && review.revision !== review.current_revision);
  const action = past ? `${REVIEW_LABELS[review.recorded_status] || 'Status set'} at revision ${review.revision} by` : 'Set by';
  return `${action} ${displayName(review.actor)}${Number.isNaN(d.getTime()) ? '' : ` on ${dayLabel(d)}`}`;
}

export function filingRanges(events, eventQuotes, blocks) {
  const ranges = new Map();
  (events || []).forEach((ev, rowIndex) => {
    const q = eventQuotes?.[ev.id];
    if (!q?.located || !q.start || !q.end) return;
    const begin = q.start.block;
    const end = q.end.block;
    if (!Number.isInteger(begin) || !Number.isInteger(end) || begin < 0 || end >= blocks.length || begin > end) return;
    for (let block = begin; block <= end; block++) {
      const len = text(blocks[block]?.text).length;
      const from = block === begin ? Math.max(0, Math.min(len, q.start.offset)) : 0;
      const to = block === end ? Math.max(0, Math.min(len, q.end.offset)) : len;
      if (to > from) {
        if (!ranges.has(block)) ranges.set(block, []);
        ranges.get(block).push({ from, to, rowIndex });
      }
    }
  });
  return ranges;
}

export function segments(value, quoteRanges = [], search = '', allowedMatches = null) {
  const str = text(value);
  const cuts = new Set([0, str.length]);
  const matches = allowedMatches ? [...allowedMatches] : [];
  if (!allowedMatches && search) {
    const hay = str.toLocaleLowerCase();
    const needle = search.toLocaleLowerCase();
    for (let cursor = 0; cursor < str.length && matches.length < 1000;) {
      const at = hay.indexOf(needle, cursor);
      if (at < 0) break;
      matches.push({ from: at, to: at + search.length });
      cursor = at + Math.max(1, search.length);
    }
  }
  for (const r of [...quoteRanges, ...matches]) {
    cuts.add(r.from);
    cuts.add(r.to);
  }
  const pts = [...cuts].sort((a, b) => a - b);
  return pts.slice(0, -1).map((from, i) => {
    const to = pts[i + 1];
    return {
      from,
      to,
      text: str.slice(from, to),
      rows: [...new Set(quoteRanges.filter(r => r.from <= from && r.to >= to).map(r => r.rowIndex))],
      search: matches.some(r => r.from <= from && r.to >= to),
    };
  }).filter(p => p.text);
}
