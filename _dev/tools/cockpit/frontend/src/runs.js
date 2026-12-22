import { count, text } from './api.js';
import { displayName, shortTime } from './trace.js';

export const GROUP_LABELS = { antigravity: 'Antigravity', claude: 'Claude', chatgpt: 'ChatGPT' };
export const { DEFAULT_TIMEOUT, TIMEOUT_RANGE, states: STATE_LABELS } = __COCKPIT__;
const ACTIVE_STATES = new Set(__COCKPIT__.active);
export const CANCELLABLE_STATES = new Set(__COCKPIT__.cancel);
const STATE_TONES = { completed: 'success', failed: 'error', timed_out: 'error', cancelled: 'muted' };

export const pickEngine = (engines, cur, def) => (engines || []).find(e => e.id === (cur ?? def)) || null;
export const effortFor = (e, cur) => (e?.efforts?.includes(cur) ? cur : e?.default_effort);
export const accountLabel = a => GROUP_LABELS[a] || text(a);
export const connectHint = e => `connect your ${accountLabel(e?.account)} account in Settings`;
export const isActive = j => ACTIVE_STATES.has(j?.state);
export const stateTone = s => (ACTIVE_STATES.has(s) ? 'warning' : STATE_TONES[s] || 'muted');
const planName = a => (a === 'chatgpt' ? 'ChatGPT plan' : a === 'claude' ? 'Claude plan' : 'Google AI plan');
export function jobEngineLabel(job) {
  const base = text(job?.params?.engine_label || job?.params?.model || job?.params?.engine) || 'Model not recorded';
  return `${base}${job?.params?.service_tier === 'priority' ? ' · Fast' : ''}`;
}
export const jobInstructionLabel = j => text(j?.params?.instruction?.label) || 'guide not recorded';

const FIXED_FAILURES = {
  model_mismatch: 'The provider used a different model. The run was rejected.',
  stale_request: 'The run settings changed. Start a new run.',
  validation_failed: 'The ledger did not pass validation.',
  isolation_violation: 'Stopped: the run tried to use a disallowed tool',
  timeout: 'Ran past the time limit',
  timed_out: 'Ran past the time limit',
  worker_restart: 'Interrupted by a server restart',
  json_missing: 'The model finished without saving a ledger.',
  json_unreadable: 'The saved ledger is not valid JSON.',
  provider_exit: 'The model service stopped with an error. Try again.',
  provider_error: 'The model service stopped with an error. Try again.',
  worker_error: 'The run could not start or finish on the server.',
  prepare_failed: 'The run could not start or finish on the server.',
  pre_repair_modified: 'The repair changed the original ledger, so it was rejected.',
  unknown_deal: 'The deal’s filing is not available.',
  filing_corrupt: 'The filing or its date differs from the assigned one.',
  instruction_missing: 'The guide for this run is missing or was altered.',
};

export function failureText(job) {
  const reason = job?.failure_reason || (['timed_out', 'cancelled'].includes(job?.state) ? job.state : null);
  if (!reason) return job?.state === 'failed' ? 'Failed' : null;
  if (FIXED_FAILURES[reason]) return FIXED_FAILURES[reason];
  const name = displayName(job.actor);
  const acc = job.params?.account;
  if (reason === 'usage_limit') {
    const resets = job.result?.usage_limit_resets_at;
    const msg = text(job.result?.usage_limit_message).trim();
    return `${name}’s ${planName(acc)} hit its usage limit${resets ? `; it resets ${shortTime(resets)}` : ''}${msg ? `. ${msg}` : ''}`;
  }
  if (reason === 'provider_refusal') {
    return acc === 'claude' ? 'Stopped by Claude’s safety filter' : 'The model refused';
  }
  if (reason === 'login_expired') {
    return `${name}’s ${accountLabel(acc || 'chatgpt')} login has expired; reconnect in Settings`;
  }
  if (reason === 'not_connected') return acc ? `No ${accountLabel(acc)} account connected` : 'No account connected';
  if (reason === 'cancelled') return `Cancelled by ${displayName(job.cancelled_by || job.actor)}`;
  return `Failed (${reason.replaceAll('_', ' ')})`;
}

export function formatElapsed(sec) {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return '';
  const t = Math.floor(sec);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  const p = n => String(n).padStart(2, '0');
  return h ? `${h} h ${p(m)} min` : m ? `${m} min ${p(s)} s` : `${s} s`;
}

function parseMs(v) {
  const t = Date.parse(v);
  return Number.isNaN(t) ? null : t;
}
export function jobElapsed(job, now = Date.now()) {
  const start = parseMs(job?.started_at);
  if (isActive(job)) return start == null ? null : Math.max(0, (now - start) / 1000);
  if (Number.isFinite(job?.result?.elapsed_seconds)) return job.result.elapsed_seconds;
  const end = parseMs(job?.ended_at);
  return start == null || end == null ? null : Math.max(0, (end - start) / 1000);
}
export function activeRunLabel(jobs, now = Date.now()) {
  const act = (jobs || []).filter(isActive);
  if (!act.length) return '';
  if (act.length > 1) return `${act.length} runs in progress`;
  if (act[0].state === 'queued') return 'Run queued';
  const el = formatElapsed(jobElapsed(act[0], now));
  return el ? `Running · ${el}` : 'Running';
}

// Codex counts cached input inside input_tokens and reasoning inside output_tokens.
export function usageText(usage, account) {
  if (!usage || typeof usage !== 'object') return '';
  const raw = usage.tokens || {};
  const parts = account === 'chatgpt' ? [raw.input_tokens, raw.output_tokens] : Object.values(raw);
  const tok = Number.isFinite(raw.total_tokens) ? raw.total_tokens : parts.filter(Number.isFinite).reduce((a, b) => a + b, 0);
  return [
    tok > 0 && (tok >= 1e6 ? `${(tok / 1e6).toFixed(1)} M tokens` : tok >= 1e3 ? `${Math.round(tok / 1e3)} k tokens` : `${tok} tokens`),
    Number.isFinite(usage.cost_usd) && `$${usage.cost_usd.toFixed(2)}`,
  ].filter(Boolean).join(' · ');
}
const pct = v => (Number.isFinite(v) ? `${Math.round(v * 100)}%` : null); // A share of the limit; can exceed 1
export function planUsageText(plan, at) {
  if (!plan || typeof plan !== 'object') return '';
  const w = plan.unifiedWindows || plan;
  const parts = [
    pct(w.five_hour?.utilization) && `5-hour: ${pct(w.five_hour?.utilization)}`,
    pct(w.seven_day?.utilization) && `weekly: ${pct(w.seven_day?.utilization)}`,
  ].filter(Boolean);
  if (!parts.length) return '';
  if (plan.at || at) parts.push(`as of ${shortTime(plan.at || at)}`);
  return parts.join(' · ');
}

export const runSummary = (effort, user, engine, label = '') => [
  engine.label,
  effort,
  label || 'default guide',
  `on ${displayName(user)}’s ${planName(engine.account)}`,
].join(' · ');

export function validTimeout(v) {
  const n = Number(v);
  return Number.isInteger(n) && n >= TIMEOUT_RANGE[0] && n <= TIMEOUT_RANGE[1];
}

export const isImported = v => Boolean(v?.imported ?? v?.started_at);

export function orderVersions(versions, { baseId = null, showHidden = false, selected = null } = {}) {
  const reported = (versions || []).some(v => v?.is_base != null);
  const list = (versions || []).map((v, index) => ({
    ...v,
    index,
    hidden: Boolean(v.hidden),
    is_base: v.kind !== 'working' && (reported ? Boolean(v.is_base) : Boolean(baseId) && v.id === baseId),
  }));
  const working = list.filter(v => v.kind === 'working' || v.id === 'working');
  const originals = list
    .filter(v => !working.includes(v) && (showHidden || !v.hidden || v.id === selected))
    .sort((a, b) => {
      const ta = parseMs(a.started_at);
      const tb = parseMs(b.started_at);
      if (ta != null && tb != null) return tb - ta || a.index - b.index;
      if (ta != null) return -1;
      if (tb != null) return 1;
      return a.index - b.index;
    });
  return { working, originals, hiddenCount: list.filter(v => v.hidden).length };
}

export const checkerLabel = c => [c?.schema_version, c?.derive_version].filter(Boolean).join(' · ');
export function versionOptionLabel(v) {
  if (v.kind === 'working' || v.id === 'working') return 'Working copy';
  const label = text(v.label || v.id);
  const inst = v.instruction_version && !label.includes(v.instruction_version) ? ` · ${v.instruction_version}` : '';
  const chk = checkerLabel(v.checker);
  return `${label}${inst}${chk ? ` · ${chk}` : ''}${v.hidden ? ' · hidden' : ''}${v.is_base ? ' · starting version' : ''}`;
}
export const liveCheckText = c => `${c?.source === 'import' ? 'Import check' : c?.source === 'quick' ? 'Quick check' : 'Live check'}: ${checkerLabel(c) || 'format unknown'}`;
export function importCheckText(c) {
  if (!c) return 'At import: not recorded';
  return `At import: ${[checkerLabel(c) || 'format not recorded', count(c.errors ?? 0, 'error'), count(c.warnings ?? 0, 'warning'),
    c.block_flags && count(c.block_flags, 'item to fix', 'items to fix'), c.repaired && 'auto-repaired'].filter(Boolean).join(', ')}`;
}
export function extractNotice(ws, inst) {
  if (!ws || !inst || (inst.sha256 && ws.base_instruction_sha256 === inst.sha256)) return '';
  const rev = ws.revision ? ` (revision ${ws.revision})` : '';
  const src = ws.base_instruction_version ? `The working copy${rev} used a different guide (${ws.base_instruction_version}).` : `The guide for the working copy${rev} is unknown.`;
  return `${src} This run creates a separate version. If you start the working copy from that version, it replaces the current one.`;
}
export function rebaseLines(preview) {
  if (!preview?.stops_applying) return [];
  const { revisions, edits, row_marks: m, row_threads: t } = preview.stops_applying;
  const rev = preview.current?.revision ?? 0;
  const s = (n, one, many) => (n === 1 ? one : many);
  return [
    revisions
      ? `${count(revisions, 'revision')} saved since the working copy last started from a version (${count(edits || 0, 'edit')} to its records) ${s(revisions, 'stops', 'stop')} applying. ${s(revisions, 'It stays', 'They stay')} in History. To bring ${s(revisions, 'it', 'them')} back, restore revision ${rev}.`
      : 'No revisions have been saved since the working copy last started from a version.',
    m?.total && `${count(m.total, 'record mark')} ${s(m.total, 'stops', 'stop')} applying (${[m.reviewed && `${m.reviewed} reviewed`, m.needs_decision && `${m.needs_decision} needs decision`, m.unreviewed && `${m.unreviewed} unreviewed`].filter(Boolean).join(', ')}).`,
    t?.total && `${count(t.total, 'record thread')} (${t.open} open) ${s(t.total, 'stays', 'stay')} with the old records and ${s(t.total, 'is', 'are')} marked with revision ${rev}.`,
    preview.deal_review?.actor && preview.deal_review.status !== 'unreviewed' && 'The working copy needs a fresh review. The previous decision stays in the history.',
  ].filter(Boolean);
}
