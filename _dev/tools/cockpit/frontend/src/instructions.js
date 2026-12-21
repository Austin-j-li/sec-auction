import { text } from './api';
import { displayName, shortTime } from './trace';

export const REMINDER = 'A change should be general — the objective, the work process, honesty about uncertainty, a repaired contradiction or a deletion — never a rule justified by one reviewed deal (AGENTS.md).';
const { NAME_MAX } = __COCKPIT__;
export const { NOTE_MAX, TEXT_MAX_BYTES } = __COCKPIT__;
const NAME_RE = /^[A-Za-z0-9._ -]+$/;

export const sha7 = sha => text(sha).slice(0, 7);
export const isDraft = item => item?.status === 'draft';
export const textBytes = value => new TextEncoder().encode(text(value)).length;
export const orderInstructions = items => [...(items || []).filter(i => !isDraft(i)), ...(items || []).filter(isDraft)];
export const defaultInstructionId = p => p?.default_id || (p?.items || []).find(i => i.is_default)?.id || null;
export function instructionOptionLabel(item) {
  const label = text(item?.label || item?.name || item?.id);
  return `${label}${isDraft(item) && !/^draft\b/i.test(label) ? ' · draft' : ''}${item?.is_default ? ' · default' : ''}`;
}
export function instructionByline(item) {
  if (!item) return '';
  if (isDraft(item)) {
    const saved = item.updated_at ? ` · saved ${shortTime(item.updated_at)}` : '';
    const by = saved && item.updated_by && item.updated_by !== item.created_by ? ` by ${displayName(item.updated_by)}` : '';
    return `Draft by ${displayName(item.created_by)}${saved}${by}`;
  }
  const who = item.published_by || item.created_by;
  const when = item.published_at || item.created_at;
  return `Published by ${displayName(who)}${when ? ` · ${shortTime(when)}` : ''}`;
}

export function nameProblem(name, items = []) {
  const v = text(name).trim();
  if (!v) return 'Give the version a name.';
  if (v.length > NAME_MAX) return `At most ${NAME_MAX} characters.`;
  if (!NAME_RE.test(v)) return 'Use letters, digits, “.”, “-”, “_” and spaces only.';
  return items.some(i => i.name && i.name.toLowerCase() === v.toLowerCase())
    ? 'Another version already has this name.'
    : '';
}

export function noteProblem(note) {
  const v = text(note).trim();
  if (!v) return 'Say what changed and why.';
  if (v.length > NOTE_MAX) return `At most ${NOTE_MAX} characters.`;
  return '';
}

function myers(a, b, a0, a1, b0, b1, maxEdits) {
  const n = a1 - a0;
  const m = b1 - b0;
  const limit = Math.min(n + m, maxEdits);
  const off = limit + 1;
  const v = new Int32Array(2 * limit + 3);
  const trace = [];
  let found = -1;
  for (let d = 0; d <= limit && found < 0; d++) {
    for (let k = -d; k <= d; k += 2) {
      let x = k === -d || (k !== d && v[off + k - 1] < v[off + k + 1]) ? v[off + k + 1] : v[off + k - 1] + 1;
      let y = x - k;
      while (x < n && y < m && a[a0 + x] === b[b0 + y]) {
        x++;
        y++;
      }
      v[off + k] = x;
      if (x >= n && y >= m) {
        found = d;
        break;
      }
    }
    trace.push(v.slice(off - d, off + d + 1));
  }
  if (found < 0) return null;
  const out = [];
  for (let d = found, x = n, y = m; d > 0; d--) {
    const prev = trace[d - 1];
    const at = k => prev[k + d - 1];
    const k = x - y;
    const prevK = k === -d || (k !== d && at(k - 1) < at(k + 1)) ? k + 1 : k - 1;
    const prevX = at(prevK);
    const prevY = prevX - prevK;
    while (x > prevX && y > prevY) {
      out.push({ type: 'same', a: a0 + --x, b: b0 + --y });
    }
    out.push(prevK === k + 1 ? { type: 'add', b: b0 + prevY } : { type: 'del', a: a0 + prevX });
    x = prevX;
    y = prevY;
    if (d === 1) {
      while (x > 0 && y > 0) {
        out.push({ type: 'same', a: a0 + --x, b: b0 + --y });
      }
    }
  }
  return out.reverse();
}

export function lineDiff(before, after, { maxEdits = 2000 } = {}) {
  const a = text(before).split('\n');
  const b = text(after).split('\n');
  let head = 0;
  let endA = a.length;
  let endB = b.length;
  while (head < endA && head < endB && a[head] === b[head]) head++;
  while (endA > head && endB > head && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const mid = myers(a, b, head, endA, head, endB, maxEdits);
  const ops = [
    ...Array.from({ length: head }, (_, i) => ({ type: 'same', a: i, b: i })),
    ...(mid || [
      ...Array.from({ length: endA - head }, (_, i) => ({ type: 'del', a: head + i })),
      ...Array.from({ length: endB - head }, (_, j) => ({ type: 'add', b: head + j })),
    ]),
    ...Array.from({ length: a.length - endA }, (_, k) => ({ type: 'same', a: endA + k, b: endB + k })),
  ];
  let added = 0;
  let removed = 0;
  for (const op of ops) {
    op.text = op.type === 'add' ? b[op.b] : a[op.a];
    if (op.type === 'add') added++;
    else if (op.type === 'del') removed++;
  }
  return { ops, exact: Boolean(mid), added, removed };
}

export function sideBySide(ops) {
  const rows = [];
  let dels = [];
  let adds = [];
  const flush = () => {
    for (let i = 0; i < Math.max(dels.length, adds.length); i++) {
      const left = dels[i] ? { n: dels[i].a + 1, text: dels[i].text } : null;
      const right = adds[i] ? { n: adds[i].b + 1, text: adds[i].text } : null;
      rows.push({ kind: left && right ? 'change' : left ? 'del' : 'add', left, right });
    }
    dels = [];
    adds = [];
  };
  for (const op of ops || []) {
    if (op.type === 'del') {
      dels.push(op);
    } else if (op.type === 'add') {
      adds.push(op);
    } else {
      flush();
      rows.push({ kind: 'same', left: { n: op.a + 1, text: op.text }, right: { n: op.b + 1, text: op.text } });
    }
  }
  flush();
  return rows;
}

export function foldRows(rows, context = 2) {
  const out = [];
  for (let i = 0; i < rows.length;) {
    if (rows[i].kind !== 'same') {
      out.push(rows[i++]);
      continue;
    }
    let j = i;
    while (j < rows.length && rows[j].kind === 'same') j++;
    const h = i === 0 ? 0 : context;
    const t = j === rows.length ? 0 : context;
    if (j - i > h + t + 1) {
      out.push(...rows.slice(i, i + h), { kind: 'gap', count: j - i - h - t }, ...rows.slice(j - t, j));
    } else {
      out.push(...rows.slice(i, j));
    }
    i = j;
  }
  return out;
}

export function inlineChange(before, after) {
  const a = text(before);
  const b = text(after);
  let h = 0;
  let t = 0;
  while (h < a.length && h < b.length && a[h] === b[h]) h++;
  while (t < a.length - h && t < b.length - h && a[a.length - 1 - t] === b[b.length - 1 - t]) t++;
  const cut = s => [s.slice(0, h), s.slice(h, s.length - t), s.slice(s.length - t)];
  return { left: cut(a), right: cut(b) };
}
