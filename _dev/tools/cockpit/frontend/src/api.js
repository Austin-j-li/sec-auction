export async function json(path, options = {}) {
  const response = await fetch(path, { cache: 'no-store', headers: { Accept: 'application/json', ...options.headers }, ...options });
  let body;
  try { body = await response.json(); } catch { body = null; }
  if (!response.ok) {
    const error = new Error(body?.error || `${response.status} ${response.statusText}`);
    error.status = response.status;
    throw error;
  }
  return body;
}

const writeHeaders = session => ({ 'Content-Type': 'application/json', 'X-Cockpit-CSRF': session.csrf_token });
const send = (path, session, payload) => json(path, { method: 'POST', headers: writeHeaders(session), body: JSON.stringify(payload) });

async function post(path, session, payload) {
  const sent = session.csrf_token;
  try { return await send(path, session, payload); }
  catch (error) {
    if (error.status !== 403 || error.message !== 'write authorization failed') throw error;
    const fresh = await json('/api/session').catch(() => null);
    if (!fresh?.csrf_token || fresh.user !== session.user || fresh.csrf_token === sent) throw error;
    session.csrf_token = fresh.csrf_token;
    return send(path, session, payload);
  }
}

const dealPath = (slug, rest) => `/api/deal/${encodeURIComponent(slug)}/${rest}`;

export function saveDeal(slug, session, payload) { return post(dealPath(slug, 'edit'), session, payload); }
export function askConversation(slug) { return json(dealPath(slug, 'ask')); }
export function askAstra(slug, session, payload) { return post(dealPath(slug, 'ask'), session, payload); }
export function commentAction(slug, session, action) { return post(dealPath(slug, 'comments'), session, action); }
export function setDealReview(slug, session, status, { revision, base_sha256 }, derive_version) {
  return post(dealPath(slug, 'review'), session, { status, revision, base_sha256, derive_version });
}
export function markSeen(slug, session, activityId) { return post(dealPath(slug, 'seen'), session, { activity_id: activityId }); }
export function markSeenOnLeave(slug, session, activityId) {
  try { return fetch(dealPath(slug, 'seen'), { method: 'POST', keepalive: true, headers: writeHeaders(session), body: JSON.stringify({ activity_id: activityId }) }).catch(() => {}); }
  catch { return Promise.resolve(); }
}
export function accountAction(session, action) { return post('/api/account/claude', session, action); }
export function jobAction(slug, session, action) { return post(dealPath(slug, 'jobs'), session, action); }
export function versionAction(slug, session, action) { return post(dealPath(slug, 'versions'), session, action); }
export function dealsAction(session, action) { return post('/api/deals', session, action); }
export function dealVisibility(slug, session, action) { return post(`/api/deals/${encodeURIComponent(slug)}/visibility`, session, { action }); }
export function chatgptAction(session, action) { return post('/api/account/chatgpt', session, action); }
export function antigravityAction(session, action) { return post('/api/account/antigravity', session, action); }
export function instructionsAction(session, action) { return post('/api/instructions', session, action); }
export function instructionPath(id, seq = null) { return `/api/instructions/${encodeURIComponent(id)}${seq != null ? `?seq=${encodeURIComponent(seq)}` : ''}`; }
export function compareQuery(slug, from, to) { return `${dealPath(slug, 'compare')}?${new URLSearchParams({ from, to })}`; }
export function activityQuery({ actor = '', slug = '', kind = '', before = '', limit = 100 } = {}) {
  const params = new URLSearchParams(Object.entries({ actor, slug, kind, before, limit }).filter(([, value]) => value !== '' && value != null));
  return `/api/activity?${params}`;
}

export const SECTIONS = ['processes', 'parties', 'events', 'questions'];
export const text = value => value == null ? '' : String(value);
export const count = (n, singular) => `${n} ${singular}${n === 1 ? '' : 's'}`;
export const sectionItems = (deal, section) => (Array.isArray(deal?.doc?.[section]) ? deal.doc[section] : []);

export function filingRanges(events, eventQuotes, blocks) {
  const ranges = new Map();
  (events || []).forEach((ev, rowIndex) => {
    const quote = eventQuotes?.[ev.id];
    if (!quote?.located || !quote.start || !quote.end) return;
    const begin = quote.start.block, end = quote.end.block;
    if (!Number.isInteger(begin) || !Number.isInteger(end) || begin < 0 || end >= blocks.length || begin > end) return;
    for (let block = begin; block <= end; block++) {
      const length = text(blocks[block]?.text).length;
      const from = block === begin ? Math.max(0, Math.min(length, quote.start.offset)) : 0;
      const to = block === end ? Math.max(0, Math.min(length, quote.end.offset)) : length;
      if (to <= from) continue;
      if (!ranges.has(block)) ranges.set(block, []);
      ranges.get(block).push({ from, to, rowIndex });
    }
  });
  return ranges;
}

export function segments(value, quoteRanges = [], search = '', allowedMatches = null) {
  const valueText = text(value);
  const cuts = new Set([0, valueText.length]);
  const matches = [];
  if (allowedMatches) matches.push(...allowedMatches);
  else if (search) {
    const haystack = valueText.toLocaleLowerCase(), needle = search.toLocaleLowerCase();
    let cursor = 0;
    while (cursor < valueText.length && matches.length < 1000) {
      const at = haystack.indexOf(needle, cursor);
      if (at < 0) break;
      matches.push({ from: at, to: at + search.length });
      cursor = at + Math.max(1, search.length);
    }
  }
  for (const range of [...quoteRanges, ...matches]) { cuts.add(range.from); cuts.add(range.to); }
  const points = [...cuts].sort((a, b) => a - b);
  return points.slice(0, -1).map((from, i) => {
    const to = points[i + 1];
    return {
      from,
      to,
      text: valueText.slice(from, to),
      rows: [...new Set(quoteRanges.filter(r => r.from <= from && r.to >= to).map(r => r.rowIndex))],
      search: matches.some(r => r.from <= from && r.to >= to),
    };
  }).filter(part => part.text);
}
