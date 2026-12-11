import { count, text } from './api';
import { displayName, shortTime } from './trace';

// Pure helpers for accounts, extraction runs and versions.
// Active engines, efforts, defaults and fast_mode come from the server (GET /api/account -> models.py).

export const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];
export const DEFAULT_EFFORT = 'xhigh';
const ACCOUNT_NAMES = { claude: 'Claude', chatgpt: 'ChatGPT', antigravity: 'Antigravity' };
export const GROUP_LABELS = { antigravity: 'Antigravity', claude: 'Claude', chatgpt: 'ChatGPT' };
export const DEFAULT_ENGINE = {
  id: 'neon4',
  label: 'Gemini 4 Neon',
  account: 'antigravity',
  group: 'antigravity',
  legacy: false,
  fast_mode: null,
  efforts: ['low', 'medium', 'high', 'xhigh'],
  default_effort: DEFAULT_EFFORT,
};
export const DEFAULT_TIMEOUT = 90;
export const TIMEOUT_RANGE = [10, 360];
export const ACTIVE_STATES = new Set(['queued', 'preparing', 'running', 'checking', 'importing']);
export const CANCELLABLE_STATES = new Set(['queued', 'preparing', 'running']);
export const CONNECT_ACTIVE_STATES = new Set(['queued', 'waiting_for_code', 'completing']);
export const CHATGPT_CONNECT_ACTIVE_STATES = new Set(['queued', 'waiting_for_approval']);
export const AGY_CONNECT_ACTIVE_STATES = new Set(['queued', 'waiting_for_code', 'completing']);
export const STATE_LABELS = {
  queued: 'Queued', preparing: 'Preparing', running: 'Running', checking: 'Checking', importing: 'Importing',
  completed: 'Completed', failed: 'Failed', timed_out: 'Timed out', cancelled: 'Cancelled',
};
export const STATE_TONES = { completed: 'success', failed: 'error', timed_out: 'error', cancelled: 'muted' };

// The engines the signed-in person may choose, from GET /api/account (sourced from _dev/tools/models.py).
export function accountEngines(account) {
  const list = Array.isArray(account?.engines) && account.engines.length ? account.engines
    : [{ ...DEFAULT_ENGINE, connected: Boolean(account?.antigravity?.connected) }];
  return list.map(engine => {
    const efforts = (engine.efforts?.length ? engine.efforts : EFFORTS).filter(effort => effort !== 'ultra');
    const fallback = efforts.includes(DEFAULT_EFFORT) ? DEFAULT_EFFORT : efforts[0];
    return {
      ...engine,
      label: engine.label || engine.id,
      group: engine.group || engine.account || 'antigravity',
      legacy: Boolean(engine.legacy),
      fast_mode: engine.fast_mode || null,
      efforts,
      default_effort: efforts.includes(engine.default_effort) ? engine.default_effort : fallback,
      connected: Boolean(engine.connected),
    };
  });
}

// Preselect the server's default engine when usable, else the first connected engine; preserve an explicit selection.
export function pickEngine(engines, current = null, defaultId = DEFAULT_ENGINE.id) {
  const usable = (engines || []).filter(engine => engine.connected);
  return usable.find(engine => engine.id === current) || usable.find(engine => engine.id === defaultId) || usable[0] || null;
}

export const effortFor = (engine, current) => engine?.efforts?.includes(current) ? current : engine?.default_effort || DEFAULT_EFFORT;
export const accountLabel = account => ACCOUNT_NAMES[account] || text(account);
export const connectHint = engine => `connect your ${accountLabel(engine?.account)} account in Settings`;

export const isActive = job => ACTIVE_STATES.has(job?.state);
export const stateTone = state => ACTIVE_STATES.has(state) ? 'warning' : STATE_TONES[state] || 'muted';

export const planName = account => account === 'chatgpt' ? 'ChatGPT plan' : account === 'claude' ? 'Claude plan' : 'Google AI plan';
export const jobEngineLabel = job => `${text(job?.params?.engine_label) || DEFAULT_ENGINE.label}${job?.params?.service_tier === 'priority' ? ' · Fast' : ''}`;
export const jobInstructionLabel = job => text(job?.params?.instruction?.label) || 'instruction not recorded';

export function failureText(job) {
  const reason = job?.failure_reason || (job?.state === 'timed_out' ? 'timed_out' : job?.state === 'cancelled' ? 'cancelled' : null);
  if (!reason) return job?.state === 'failed' ? 'Failed' : null;
  const name = displayName(job.actor), account = job.params?.account;
  switch (reason) {
    case 'usage_limit': {
      const resets = job.result?.usage_limit_resets_at, message = text(job.result?.usage_limit_message).trim();
      return `${name}’s ${planName(account)} hit its usage limit${resets ? `; it resets ${shortTime(resets)}` : ''}${message ? `. ${message}` : ''}`;
    }
    case 'provider_refusal': return String(job.params?.engine || '').startsWith('fable') ? 'Blocked by Fable’s safety filter' : 'The model refused';
    case 'isolation_violation': return 'Stopped: the run tried to use a disallowed tool';
    case 'login_expired': return `${name}’s ${accountLabel(account || 'chatgpt')} login has expired; reconnect in Settings`;
    case 'timeout':
    case 'timed_out': return 'Ran past the time limit';
    case 'not_connected': return `No ${accountLabel(account || 'antigravity')} account connected`;
    case 'cancelled': return `Cancelled by ${displayName(job.cancelled_by || job.actor)}`;
    case 'worker_restart': return 'Interrupted by a server restart';
    default: return `Failed (${reason})`;
  }
}

export function formatElapsed(seconds) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '';
  const total = Math.floor(seconds), h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60), s = total % 60;
  const pad = n => String(n).padStart(2, '0');
  if (h) return `${h} h ${pad(m)} min`;
  if (m) return `${m} min ${pad(s)} s`;
  return `${s} s`;
}

const time = value => { const t = Date.parse(value); return Number.isNaN(t) ? null : t; };

export function jobElapsed(job, now = Date.now()) {
  const start = time(job?.started_at);
  if (isActive(job)) return start == null ? null : Math.max(0, (now - start) / 1000);
  if (Number.isFinite(job?.result?.elapsed_seconds)) return job.result.elapsed_seconds;
  const end = time(job?.ended_at);
  return start == null || end == null ? null : Math.max(0, (end - start) / 1000);
}

export function activeRunLabel(jobs, now = Date.now()) {
  const active = (jobs || []).filter(isActive);
  if (active.length === 0) return '';
  if (active.length > 1) return `${active.length} extractions running`;
  const [job] = active;
  if (job.state === 'queued') return 'Extraction queued';
  const elapsed = formatElapsed(jobElapsed(job, now));
  return elapsed ? `Extracting · ${elapsed}` : 'Extracting';
}

export function usageText(usage) {
  if (!usage || typeof usage !== 'object') return '';
  const raw = usage.tokens || {};
  const tokens = Number.isFinite(raw.total_tokens)
    ? raw.total_tokens
    : Object.values(raw).filter(Number.isFinite).reduce((sum, n) => sum + n, 0);
  const parts = [];
  if (tokens > 0) parts.push(tokens >= 1e6 ? `${(tokens / 1e6).toFixed(1)} M tokens` : tokens >= 1e3 ? `${Math.round(tokens / 1e3)} k tokens` : `${tokens} tokens`);
  if (Number.isFinite(usage.cost_usd)) parts.push(`$${usage.cost_usd.toFixed(2)}`);
  return parts.join(' · ');
}

function percent(value) {
  if (!Number.isFinite(value)) return null;
  return `${Math.round(value <= 1 ? value * 100 : value)}%`;
}

export function planUsageText(plan, at) {
  if (!plan || typeof plan !== 'object') return '';
  const windows = plan.unifiedWindows || plan;
  const five = percent(windows.five_hour?.utilization), week = percent(windows.seven_day?.utilization);
  const parts = [five && `5-hour: ${five}`, week && `weekly: ${week}`].filter(Boolean);
  if (!parts.length) return '';
  const when = plan.at || at;
  if (when) parts.push(`as of ${shortTime(when)}`);
  return parts.join(' · ');
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export function dateWithYear(value) {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? text(value) : `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

export function runSummary(effort, user, engine = DEFAULT_ENGINE, instructionLabel = '') {
  return [engine.label, effort, instructionLabel || 'default instruction', `on ${displayName(user)}’s ${planName(engine.account)}`].join(' · ');
}

export function validTimeout(value) {
  const n = Number(value);
  return Number.isInteger(n) && n >= TIMEOUT_RANGE[0] && n <= TIMEOUT_RANGE[1];
}

export const isImported = version => Boolean(version?.imported ?? version?.started_at);

export function orderVersions(versions, { baseId = null, showHidden = false, selected = null } = {}) {
  const reported = (versions || []).some(version => version?.is_base != null);
  const list = (versions || []).map((version, index) => ({
    ...version,
    index,
    hidden: Boolean(version.hidden),
    is_base: version.kind !== 'working' && (reported ? Boolean(version.is_base) : Boolean(baseId) && version.id === baseId),
  }));
  const working = list.filter(version => version.kind === 'working' || version.id === 'working');
  const originals = list.filter(version => !working.includes(version) && (showHidden || !version.hidden || version.id === selected));
  originals.sort((a, b) => {
    const ta = time(a.started_at), tb = time(b.started_at);
    if (ta != null && tb != null) return tb - ta || a.index - b.index;
    if (ta != null) return -1;
    if (tb != null) return 1;
    return a.index - b.index;
  });
  return { working, originals, hiddenCount: list.filter(version => version.hidden).length };
}

export function versionOptionLabel(version) {
  if (version.kind === 'working' || version.id === 'working') return 'Working copy · editable';
  const label = text(version.label || version.id);
  const instruction = version.instruction_version && !label.includes(version.instruction_version) ? ` · ${version.instruction_version}` : '';
  const checker = checkerLabel(version.checker);
  return `${label}${instruction}${checker ? ` · ${checker}` : ''}${version.hidden ? ' · hidden' : ''}${version.is_base ? ' · base' : ''}`;
}

export const checkerLabel = checker => [checker?.schema_version, checker?.derive_version].filter(Boolean).join(' · ');

export function liveCheckText(check) {
  const prefix = check?.source === 'import' ? 'Import check' : check?.source === 'quick' ? 'Quick check' : 'Live check';
  return `${prefix}: ${checkerLabel(check) || 'schema version unknown'}`;
}

export function importCheckText(checker) {
  if (!checker) return 'At import: not recorded';
  const parts = [
    checkerLabel(checker) || 'schema version not recorded',
    count(checker.errors ?? 0, 'error'),
    count(checker.warnings ?? 0, 'warning'),
    checker.block_flags ? count(checker.block_flags, 'hard block') : '',
    checker.repaired ? 'auto-repaired' : '',
  ].filter(Boolean);
  return `At import: ${parts.join(', ')}`;
}

export function extractNotice(workspace, instruction) {
  if (!workspace || !instruction) return '';
  const known = workspace.base_instruction_sha256 && instruction.sha256;
  if (known ? workspace.base_instruction_sha256 === instruction.sha256 : text(workspace.base_instruction_version) === text(instruction.name)) return '';
  const under = workspace.base_instruction_version || 'another instruction';
  const revision = workspace.revision ? ` (revision ${workspace.revision})` : '';
  return `The working copy${revision} is under ${under}. This run becomes a separate version and is not merged into it; using it as the base replaces the working copy.`;
}

export function rebaseLines(preview) {
  if (!preview?.stops_applying) return [];
  const { revisions, edits, row_marks: marks, row_threads: threads } = preview.stops_applying;
  const current = preview.current || {};
  const revision = current.revision ?? 0;
  const agree = (n, one, many) => n === 1 ? one : many;
  const lines = [];
  lines.push(revisions
    ? `${count(revisions, 'revision')} saved on the current base (${count(edits || 0, 'edit')} to its records) ${agree(revisions, 'stops', 'stop')} applying. ${agree(revisions, 'It stays', 'They stay')} in History; restoring revision ${revision}, not revision 0, brings ${agree(revisions, 'it', 'them')} back.`
    : 'No revisions have been saved on the current base.');
  if (marks?.total) lines.push(`${count(marks.total, 'record mark')} ${agree(marks.total, 'stops', 'stop')} applying (${[marks.reviewed && `${marks.reviewed} reviewed`, marks.needs_decision && `${marks.needs_decision} needs decision`, marks.unreviewed && `${marks.unreviewed} unreviewed`].filter(Boolean).join(', ')}).`);
  if (threads?.total) lines.push(`${count(threads.total, 'record thread')} (${threads.open} open) ${agree(threads.total, 'stays', 'stay')} with the old records and ${agree(threads.total, 'reads', 'read')} “on an earlier base (revision ${revision})”.`);
  if (preview.deal_review?.actor && preview.deal_review.status !== 'unreviewed') lines.push(`The deal’s review status stays, marked as edited since revision ${preview.deal_review.revision}.`);
  return lines;
}
