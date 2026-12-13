import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Checkbox, Field, Input, Select, Textarea } from '@fluentui/react-components';
import { ArrowDownIcon, ArrowsSplitIcon, ArrowUpIcon, ChatCircleIcon, InfoIcon, PlusIcon, QuotesIcon, TrashIcon, WarningIcon } from '@phosphor-icons/react';
import SplitPane from './SplitPane';
import Comments from './Comments';
import { count, text } from './api';
import { changedByOther, displayName, initials, shortTime } from './trace';
import { Dot, Empty, Message, SeverityGlyph } from './ui';

const SEVERITY_RANK = { error: 0, warning: 1, high: 1, medium: 2, low: 3, info: 3 };
const ISSUE_CAP = 6;
const EXIT_TYPES = new Set(['dropped_by_target', 'withdrew', 'did_not_submit', 'not_selected_at_signing']);
const WHOLE_BID_TYPES = new Set(['bid']);
const BID_TYPES = new Set(['bid', 'other_scope_bid']);

export function compact(value, length = 118) {
  const s = text(value);
  return s.length > length ? `${s.slice(0, length - 1)}…` : s;
}

function formatRange(lo, hi) {
  if (lo == null && hi == null) return '—';
  if (lo != null && hi != null) return lo === hi ? String(lo) : `${lo}–${hi}`;
  if (lo != null) return `≥${lo}`;
  return `≤${hi}`;
}

function parseNumber(raw, { integer = false } = {}) {
  const s = text(raw).trim();
  if (!s) return null;
  const n = Number(s);
  if (!Number.isFinite(n)) return raw;
  return integer ? Math.trunc(n) : n;
}

function CsvInput({ value, disabled, placeholder, mono = false, onCommit }) {
  const joined = Array.isArray(value) ? value.join(', ') : '';
  const [draft, setDraft] = useState(joined);
  const focused = useRef(false);
  useEffect(() => { if (!focused.current) setDraft(joined); }, [joined]);
  function commit(raw, { normalize = false } = {}) {
    const items = raw.split(',').map(part => part.trim()).filter(Boolean);
    const next = items.length ? items : null;
    if (normalize) setDraft(items.join(', '));
    const cur = Array.isArray(value) && value.length ? value : null;
    const same = cur === next || (Array.isArray(cur) && Array.isArray(next) && cur.length === next.length && cur.every((v, i) => v === next[i]));
    if (!same) onCommit(next);
  }
  return <Input
    value={draft}
    disabled={disabled}
    placeholder={placeholder}
    input={mono ? { className: 'mono' } : undefined}
    onFocus={() => { focused.current = true; }}
    onChange={(_, data) => { setDraft(data.value); commit(data.value); }}
    onBlur={() => { focused.current = false; commit(draft, { normalize: true }); }}
    onKeyDown={event => { if (event.key === 'Enter') commit(draft, { normalize: true }); }}
  />;
}

// Holds the typed text while focused so partial numbers such as "12." survive; commits valid numbers live and normalizes on blur or Enter.
function NumberInput({ value, integer = false, disabled, onCommit }) {
  const shown = text(value);
  const [draft, setDraft] = useState(shown);
  const focused = useRef(false);
  useEffect(() => { if (!focused.current) setDraft(shown); }, [shown]);
  function commit(raw = draft, { normalize = true } = {}) {
    const parsed = parseNumber(raw, { integer });
    if (normalize) setDraft(text(parsed));
    if (parsed !== (value ?? null)) onCommit(parsed);
  }
  return <Input
    value={draft}
    disabled={disabled}
    inputMode={integer ? undefined : 'decimal'}
    input={{ className: 'mono' }}
    onFocus={() => { focused.current = true; }}
    onChange={(_, data) => {
      setDraft(data.value);
      const trimmed = data.value.trim();
      if (!trimmed || Number.isFinite(Number(trimmed))) commit(data.value, { normalize: false });
    }}
    onBlur={() => { focused.current = false; commit(draft, { normalize: true }); }}
    onKeyDown={event => { if (event.key === 'Enter') commit(draft, { normalize: true }); }}
  />;
}

// Each group pairs the condition under which the form shows some fields with those fields. The forms render
// from these conditions, and a selector change clears (sets to null) any present field that is no longer shown.
function shownFields(groups) {
  return new Set(groups.filter(([on]) => on).flatMap(([, fields]) => fields));
}

function hiddenFieldClears(record, groups) {
  const shown = shownFields(groups);
  return Object.fromEntries(groups.flatMap(([, fields]) => fields)
    .filter(field => !shown.has(field) && record[field] != null)
    .map(field => [field, null]));
}

function eventFieldGroups(et, role, choices) {
  const cohortLinkTypes = new Set(choices?.cohort_link_event_types || []);
  const outsideCohortTypes = new Set(choices?.outside_cohorts_event_types || []);
  const aggCohortLinkTypes = new Set(choices?.aggregate_cohort_link_event_types || []);
  const cohortFromAllowed = aggCohortLinkTypes.has(et) || EXIT_TYPES.has(et) || et === 'bidding_group_changed';
  return [
    [choices?.inferred_event_types?.includes(et), ['inferred']],
    [et === 'nda_signed', ['reused_nda']],
    [et === 'withdrew', ['scope_pivot_partial']],
    [et === 'merger_agreement_signed', ['partial_signing']],
    [role === 'cohort', ['count']],
    [(role === 'bidder' && cohortLinkTypes.has(et)) || (role === 'cohort' && cohortFromAllowed), ['from_cohorts']],
    [role === 'bidder' && outsideCohortTypes.has(et), ['outside_cohorts']],
    [et === 'round_opened', ['round_num', 'opening_trigger', 'finality', 'invited_ids', 'excluded_ids']],
    [et === 'deadline_set' || et === 'deadline_revised', ['due_date', 'due_date_text', 'recipient_party_ids']],
    [et === 'deadline_revised', ['prior_due_date']],
    [['deadline_revised', 'deadline', 'bid', 'stage_admission'].includes(et), ['request_id']],
    [et === 'deadline', ['deadline_outcome', 'last_late_bid_date']],
    [EXIT_TYPES.has(et), ['exit_reason']],
    [Object.values(choices?.basis_event_type || {}).includes(et), ['inferred_basis']],
    [BID_TYPES.has(et), ['alternative_to', 'stock', 'cvr', 'has_agreement_markup', 'uninvited', 'markup_withdrawn', 'conditions']],
    [WHOLE_BID_TYPES.has(et), ['reaffirms_prior', 'same_offer_as']],
    [et === 'other_scope_bid', ['other_scope']],
    [BID_TYPES.has(et) && et !== 'other_scope_bid', ['upfront', 'unpriced_basis']],
    [role === 'cohort' && (et === 'bid' || et === 'other_scope_bid'), ['mixed_cohort_formality']],
    [et === 'bidding_group_changed', ['group_change']],
    [et === 'activist', ['activist_stance']],
    [et === 'exclusivity_changed', ['exclusivity_action', 'exclusivity_days']],
    [et === 'differential_info', ['info_kind', 'recipient_party_ids', 'excluded_party_ids']],
    [et === 'other_material_event', ['material_kind']],
  ];
}

function partyFieldGroups(role, bidderType) {
  const bidderRole = role === 'bidder' || role === 'cohort';
  return [
    [bidderRole, ['bidder_type', 'scope_only_partial']],
    [role === 'cohort' && bidderType === 'unknown', ['type_bound_note']],
  ];
}

function processFieldGroups(processNum) {
  return [[processNum >= 2, ['restart_basis', 'last_acquirer_contact_date']]];
}

const COUNT_KINDS_WITHOUT_N = ['several', 'some', 'unknown', 'cohort_remainder'];
function countFieldGroups(kind) {
  return [
    [kind === 'range', ['lo', 'hi']],
    [Boolean(kind) && kind !== 'range' && !COUNT_KINDS_WITHOUT_N.includes(kind), ['n']],
  ];
}

function revealSelectedListItem(container, selector, horizontalChild = null) {
  const target = container?.querySelector(selector);
  if (!container || !target) return;
  if (container.parentElement?.classList.contains('split-horizontal')) {
    const scroller = horizontalChild ? container.querySelector(horizontalChild) : container;
    if (!scroller) return;
    const item = target.getBoundingClientRect(), view = scroller.getBoundingClientRect();
    if (item.left < view.left + 12) scroller.scrollLeft += item.left - view.left - 12;
    else if (item.right > view.right - 12) scroller.scrollLeft += item.right - view.right + 12;
  } else {
    const item = target.getBoundingClientRect(), view = container.getBoundingClientRect();
    const head = container.querySelector('.section-head')?.getBoundingClientRect().height || 0;
    if (item.top < view.top + head + 12 || item.bottom > view.bottom - 12) container.scrollTop += item.top - view.top - head - Math.min(90, container.clientHeight * 0.22);
  }
}

function useRevealSelected(listRef, selector, horizontalChild, selectedKey) {
  useEffect(() => {
    const container = listRef.current;
    if (!container) return;
    const reveal = () => revealSelectedListItem(container, selector, horizontalChild);
    const frame = requestAnimationFrame(reveal);
    const observer = new ResizeObserver(reveal);
    observer.observe(container);
    return () => { cancelAnimationFrame(frame); observer.disconnect(); };
  }, [selectedKey]);
}

export function fieldLabel(label, dirty = false) {
  if (!dirty) return label;
  return { children: <>{label}<span className="edited-mark" aria-hidden="true"> · edited</span></> };
}

function FieldAuthor({ author, field, onOpenRevision }) {
  if (!author?.actor) return null;
  const label = [displayName(author.actor), author.at && shortTime(author.at), author.revision != null && `revision ${author.revision}`].filter(Boolean).join(' · ');
  return <span className="field-author">
    <Button appearance="subtle" className="link-button" aria-label={`${field} last changed by ${label}; open history`} onClick={() => onOpenRevision?.(author.revision)}>{label}</Button>
  </span>;
}

function RowMarks({ trace, uid }) {
  const other = changedByOther(trace?.authors?.[uid], trace?.user, trace?.seenRevision);
  const open = trace?.counts?.[uid]?.open || 0;
  if (!other && !open) return null;
  return <span className="row-marks mono">
    {other && <span className="initials-mark" title={`Changed by ${displayName(other)} since your last visit`}>{initials(other)}</span>}
    {open > 0 && <span className="thread-mark" title={count(open, 'open thread')}><ChatCircleIcon size={12} aria-hidden="true"/>{open}<span className="sr-only"> open threads</span></span>}
  </span>;
}

function Issues({ issues, pageHint }) {
  const [expanded, setExpanded] = useState(false);
  const list = [...(issues || [])].sort((a, b) => (SEVERITY_RANK[a.severity] ?? 3) - (SEVERITY_RANK[b.severity] ?? 3));
  if (pageHint) list.push({ severity: 'info', code: 'page_hint', message: pageHint });
  if (!list.length) return null;
  const shown = expanded ? list : list.slice(0, ISSUE_CAP);
  return <div className="issues">
    <ul>
      {shown.map((issue, i) => <li key={i} className={`issue ${issue.severity || 'info'}`}>
        <SeverityGlyph severity={issue.severity === 'high' ? 'warning' : issue.severity} size={16}/>
        <code className="issue-code">{issue.code || issue.severity || 'info'}</code>
        <span className="issue-message">{issue.path && <span className="issue-column">{issue.path} · </span>}{issue.message}</span>
      </li>)}
    </ul>
    {list.length > ISSUE_CAP && <Button appearance="subtle" className="text-button" onClick={() => setExpanded(v => !v)}>
      {expanded ? 'Show fewer' : `Show ${list.length - ISSUE_CAP} more`}
    </Button>}
  </div>;
}

function RecordActions({ editable, canUp, canDown, onUp, onDown, onClone, onDelete }) {
  if (!editable) return null;
  return <div className="record-actions">
    <Button appearance="subtle" disabled={!canUp} icon={<ArrowUpIcon size={16}/>} onClick={onUp}>Move up</Button>
    <Button appearance="subtle" disabled={!canDown} icon={<ArrowDownIcon size={16}/>} onClick={onDown}>Move down</Button>
    {onClone && <Button appearance="subtle" icon={<ArrowsSplitIcon size={16}/>} onClick={onClone}>Clone</Button>}
    <Button appearance="subtle" className="danger" icon={<TrashIcon size={16}/>} onClick={onDelete}>Delete</Button>
  </div>;
}

function SourceSummary({ ev, quote, onShowFiling }) {
  return <div className="source-summary">
    {quote?.located
      ? <span className="source-status"><QuotesIcon size={16} className="tone-quote" aria-hidden="true"/>
          <span>Quote located{quote.found_page && <> · <span className="mono">p. {quote.found_page}</span></>}{quote.occurrences > 1 && <> · <span className="mono">{quote.occurrences}</span> occurrences</>}</span>
        </span>
      : ev?.quote
        ? <span className="source-status"><WarningIcon size={16} className="tone-warning" aria-hidden="true"/><span>Quote not located in the filing</span></span>
        : <span className="source-status"><InfoIcon size={16} className="tone-muted" aria-hidden="true"/><span>No quote recorded</span></span>}
    {quote?.located && <Button appearance="secondary" onClick={() => onShowFiling(ev.id)}>Show in filing</Button>}
  </div>;
}

// Compact read-only derived readout bar shown inside the event editor, recomputed on save.
function DerivedStrip({ derivedEvent, derivedBid, readings, onJumpEvent }) {
  if (!derivedEvent && !derivedBid) return null;
  const cells = [];
  const bid = derivedBid || (derivedEvent?.formality ? derivedEvent : null);
  if (bid) {
    const cues = [bid.basis_documents && 'Documents', bid.basis_final_round && 'Final round',
      bid.basis_definitive_neg && 'Definitive negotiation'].filter(Boolean);
    const other = (readings || []).filter(r => bid[r] && !['T0', 'T1', 'T1_T2'].includes(r) && bid[r] !== bid.T1);
    cells.push({ label: 'Formality', value: ['T0', 'T1', 'T1_T2'].filter(r => bid[r]).map(r => r + ' ' + bid[r]).join(' · ') });
    if (cues.length) cells.push({ label: 'Basis for T0', value: cues.join(' · ') });
    if (other.length) cells.push({ label: 'Other results', value: other.map(r => r + ' ' + bid[r]).join(' · ') });
    cells.push({ label: 'Conditions', value: [bid.conditions, bid.conditions_basis].filter(Boolean).join(' · ') });
    if (bid.heavy_triggers) cells.push({ label: 'Downgrade triggers', value: bid.heavy_triggers });
    if (bid.formal_upgrade_readings) cells.push({ label: 'Formal upgrade', value: bid.formal_upgrade_readings });
    if (bid.same_offer_as || bid.price_low != null || bid.price_high != null) {
      const mix = bid.stock_pct === 0 ? 'Cash' : typeof bid.stock_pct === 'number' ? bid.stock_pct + '% stock' : bid.stock_pct;
      cells.push({ label: bid.same_offer_as ? 'Standing offer' : 'Upfront', value: <>
        {[formatRange(bid.price_low, bid.price_high), mix].filter(Boolean).join(' · ')}
        {bid.same_offer_as && <> · <Button appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(bid.same_offer_as)}>From {bid.same_offer_as}</Button></>}
      </> });
    }
    if (bid.cvr_terms) cells.push({ label: 'Contingent payment', value: [bid.cvr_value, bid.cvr_terms].filter(v => v != null).join(' · ') });
    if (bid.price_obs_terms__T1 != null) {
      cells.push({ label: 'Price observation', value: `T1 ${bid.price_obs_terms__T1 ? 'Yes' : 'No'} · T1_T2 ${bid.price_obs_terms__T1_T2 ? 'Yes' : 'No'}` });
      cells.push({ label: 'With financing persistence',
        value: [bid.financing_persistent, bid.T1_fin_persist, bid.price_obs_terms__T1_fin_persist ? 'Price included' : 'Price excluded'].join(' · ') });
    }
    if (bid.response_timing) cells.push({ label: 'Bid timing', value: bid.response_timing });
    if (bid.participation_status) cells.push({ label: 'Participation', value: bid.participation_status });
  }
  if (derivedEvent?.request_id && derivedEvent.request_id !== derivedEvent.event_id) {
    cells.push({ label: 'Request', value: <Button appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(derivedEvent.request_id)}>{derivedEvent.request_id}</Button> });
  }
  if (derivedEvent && (derivedEvent.live_lo != null || derivedEvent.live_hi != null)) {
    const live = formatRange(derivedEvent.live_lo, derivedEvent.live_hi);
    const pt = derivedEvent.live_point != null && String(derivedEvent.live_point) !== live ? ` (pt ${derivedEvent.live_point})` : '';
    cells.push({ label: 'Live bidders', value: `${live}${pt}` });
  }
  if (derivedEvent?.exit_actor || derivedEvent?.exit__inferred_as_dropout) {
    const exitParts = [
      derivedEvent.exit_actor && `actor:${derivedEvent.exit_actor}`,
      derivedEvent.exit_source && derivedEvent.exit_source,
      derivedEvent.exit__inferred_as_dropout && `C1:${derivedEvent.exit__inferred_as_dropout}`,
      derivedEvent.exit__inferred_as_censoring && `C2:${derivedEvent.exit__inferred_as_censoring}`,
    ].filter(Boolean);
    cells.push({ label: 'Exit coding', value: exitParts.join(' · ') });
  }
  if (!cells.length) return null;
  return <div className="derived-strip" aria-label="Derived econometric metrics">
    <span className="derived-strip-tag mono">Derived</span>
    <dl className="derived-strip-grid">
      {cells.map(cell => <div key={cell.label}>
        <dt>{cell.label}</dt>
        <dd className="mono">{cell.value}</dd>
      </div>)}
    </dl>
  </div>;
}

// Build interleaved event list: editable doc.events + read-only synthetic auto-exit rows from derived.events.
function buildInterleavedEvents(docEvents, derivedEvents) {
  const realIds = new Set((docEvents || []).map(ev => ev.id));
  const afterMap = new Map();
  const leading = [];
  let lastRealId = null;
  for (const dev of derivedEvents || []) {
    if (!dev.is_synthetic && realIds.has(dev.event_id)) {
      lastRealId = dev.event_id;
    } else if (dev.is_synthetic) {
      if (lastRealId == null) leading.push(dev);
      else {
        if (!afterMap.has(lastRealId)) afterMap.set(lastRealId, []);
        afterMap.get(lastRealId).push(dev);
      }
    }
  }
  const items = [];
  for (const syn of leading) items.push({ kind: 'synthetic', id: syn.event_id, derived: syn });
  for (const ev of docEvents || []) {
    items.push({ kind: 'real', id: ev.id, ev });
    for (const syn of afterMap.get(ev.id) || []) {
      items.push({ kind: 'synthetic', id: syn.event_id, derived: syn });
    }
  }
  return items;
}

function EventSummary({ item, selected, partyMap, labels, derivedEvent, derivedBid, quote, review, hasError, trace, onClick }) {
  if (item.kind === 'synthetic') {
    const d = item.derived;
    const live = d.live_lo != null || d.live_hi != null ? formatRange(d.live_lo, d.live_hi) : '';
    return <button type="button" className={`event-item synthetic ${selected ? 'selected' : ''}`} onClick={onClick}>
      <span className="event-line">
        <span className="synthetic-badge mono">auto-exit</span>
        <span className="event-date mono">{d.when || d.sort_date || '—'}</span>
        {live && <span className="live-chip mono" title="Live bidders after this event">{live} live</span>}
      </span>
      <span className="event-text" title={[d.event, d.who, d.inferred_basis].filter(Boolean).join(' · ')}>
        <strong>{d.event || d.event_type}</strong>
        <span className="event-detail">{[d.who, d.inferred_basis].filter(Boolean).join(' · ')}</span>
      </span>
    </button>;
  }

  const ev = item.ev;
  const isNew = text(ev.id).startsWith('new-');
  const when = ev.date || ev.when || 'Date unstated';
  const party = ev.party_id === 'target' ? 'Target' : (partyMap.get(ev.party_id)?.name || ev.party_id || '');
  const evLabel = labels?.[ev.event_type] || ev.event_type || 'Untitled event';
  const detail = [party, ev.process_id, ev.round_id || ev.stage].filter(Boolean).join(' · ');
  const reviewLabel = review?.status === 'reviewed' ? 'Reviewed' : review?.status === 'needs_decision' ? 'Needs decision' : '';
  const live = derivedEvent && (derivedEvent.live_lo != null || derivedEvent.live_hi != null)
    ? formatRange(derivedEvent.live_lo, derivedEvent.live_hi)
    : '';
  const t1 = derivedBid?.T1;
  const cond = derivedBid?.conditions;

  return <button type="button" id={`row-${ev.id}`} className={`event-item ${selected ? 'selected' : ''}`} onClick={onClick}>
    <span className="event-line">
      {isNew
        ? <span className="event-number mono tone-warning"><Dot tone="warning"/> New</span>
        : <span className="event-number mono">{ev.id}</span>}
      <span className="event-date mono" title={when}>{when}</span>
      {hasError && <Dot tone="error" title="Validation error"/>}
      <RowMarks trace={trace} uid={ev.id}/>
      {quote && (quote.located
        ? <span className="quote-location mono">{quote.found_page ? `p. ${quote.found_page}` : 'located'}</span>
        : <span className="quote-location missing"><WarningIcon size={12} className="tone-warning" aria-hidden="true"/> no quote</span>)}
      {reviewLabel && <span className="event-review"><Dot tone={review.status === 'reviewed' ? 'success' : 'warning'} title={reviewLabel}/><span className="sr-only">{reviewLabel}</span></span>}
    </span>
    <span className="event-text" title={[evLabel, detail].filter(Boolean).join(' · ')}>
      <strong>{evLabel}</strong>
      {detail && <span className="event-detail">{detail}</span>}
    </span>
    {(live || t1 || cond) && <span className="event-badges mono">
      {live && <span className="live-chip">{live} live</span>}
      {t1 && <span className="meta-chip">T1:{t1}</span>}
      {cond && <span className={`meta-chip ${cond === 'Heavy' ? 'tone-warning' : ''}`}>{cond}</span>}
    </span>}
  </button>;
}

function SyntheticInspector({ derivedEvent, onJumpEvent }) {
  const fields = [
    ['Event type', derivedEvent.event || derivedEvent.event_type],
    ['When', derivedEvent.when || derivedEvent.sort_date],
    ['Sort date', derivedEvent.sort_date],
    ['Party', `${derivedEvent.who || ''} (${derivedEvent.party_id || ''})`],
    ['Process / Round', `${derivedEvent.process_id || '—'} · ${derivedEvent.round_id || derivedEvent.stage || '—'}`],
    ['Inferred basis', derivedEvent.inferred_basis],
    ['Exit actor', derivedEvent.exit_actor],
    ['Exit reason', derivedEvent.exit_reason],
    ['C1 (dropout)', derivedEvent.exit__inferred_as_dropout],
    ['C2 (censoring)', derivedEvent.exit__inferred_as_censoring],
    ['Live bidders', formatRange(derivedEvent.live_lo, derivedEvent.live_hi)],
    ['Note', derivedEvent.note],
  ].filter(([, v]) => v != null && text(v).trim() !== '');

  return <div className="synthetic-inspector">
    <div className="editor-head">
      <div>
        <h2><span className="synthetic-badge mono">auto-exit</span> {derivedEvent.event || derivedEvent.event_type}</h2>
        <p><span className="mono">{derivedEvent.when || derivedEvent.sort_date}</span> · {derivedEvent.who}</p>
      </div>
    </div>
    <p className="section-note">This read-only exit row was deterministically auto-closed by <code className="mono">derive.py</code> under the silent-exit rules. Edit the underlying JSON events (such as invitations, explicit exits, or deadlines) to change it.</p>
    {derivedEvent.source_event_id && onJumpEvent && <p className="section-note">
      Triggered by event <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(derivedEvent.source_event_id)}>{derivedEvent.source_event_id}</Button>
    </p>}
    <dl className="settings-status">
      {fields.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="mono">{text(v)}</dd></div>)}
    </dl>
  </div>;
}

function EventEditorForm({ deal, ev, choices, editable, dirtyFields, authors, onEdit, onOpenRevision }) {
  const parties = deal.doc?.parties || [];
  const processes = deal.doc?.processes || [];
  const events = deal.doc?.events || [];
  const roundOptions = useMemo(() => {
    const seen = new Set();
    const list = [];
    for (const item of events) {
      if (item.event_type === 'round_opened' && item.round_id && !seen.has(item.round_id)) {
        seen.add(item.round_id);
        list.push({ id: item.round_id, process_id: item.process_id || '?', round_num: item.round_num });
      }
    }
    if (ev.round_id && !seen.has(ev.round_id)) {
      list.push({ id: ev.round_id, process_id: ev.process_id || '?', round_num: null });
    }
    return list;
  }, [events, ev.round_id, ev.process_id]);
  const nextRoundId = useMemo(() => {
    let top = 0;
    for (const item of events) {
      const m = /^r(\d+)$/.exec(text(item.round_id));
      if (m) top = Math.max(top, Number(m[1]));
    }
    return `r${top + 1}`;
  }, [events]);
  const nextRoundNum = procId => events
    .filter(item => item.event_type === 'round_opened' && item.process_id === procId && Number.isInteger(item.round_num))
    .reduce((m, item) => Math.max(m, item.round_num), 0) + 1;
  const roleOf = partyId => partyId === 'target' ? 'target' : parties.find(p => p.id === partyId)?.role || '';
  const cohorts = parties.filter(p => p.role === 'cohort');
  const et = ev.event_type || '';
  const earlier = events.slice(0, events.findIndex(other => other.id === ev.id))
    .filter(other => other.process_id === ev.process_id);
  const requests = earlier.filter(other => other.event_type === 'deadline_set' &&
    (et === 'bid' || (other.round_id === ev.round_id && other.stage === ev.stage)));
  const roundRefEvents = useMemo(() => {
    if (et !== 'round_opened' || !ev.round_id) return [];
    const hasOtherOpener = events.some(
      item => item.id !== ev.id && item.event_type === 'round_opened' && item.round_id === ev.round_id,
    );
    if (hasOtherOpener) return [];
    return events.filter(item => item.id !== ev.id && item.round_id === ev.round_id).map(item => item.id);
  }, [et, ev.id, ev.round_id, events]);
  const roundIdLocked = roundRefEvents.length > 0;
  const set = (patch) => onEdit('events', ev.id, patch);
  const setNested = (key, subPatch) => set({ [key]: { ...(ev[key] || {}), ...subPatch } });
  const setClearing = patch => {
    const next = { ...ev, ...patch };
    if (patch.event_type === 'round_opened') {
      if (!next.round_id) {
        patch = { ...patch, round_id: nextRoundId, stage: null };
        next.round_id = nextRoundId;
        next.stage = null;
      }
      if (next.round_num == null) {
        const rn = nextRoundNum(next.process_id);
        patch = { ...patch, round_num: rn };
        next.round_num = rn;
      }
      if (!next.opening_trigger) {
        patch = { ...patch, opening_trigger: 'competitive_outreach' };
        next.opening_trigger = 'competitive_outreach';
      }
      if (!next.finality) {
        patch = { ...patch, finality: 'not_final' };
        next.finality = 'not_final';
      }
    }
    const nextRole = roleOf(next.party_id);
    const clears = hiddenFieldClears(next, eventFieldGroups(next.event_type || '', nextRole, choices));
    if (nextRole !== 'cohort') {
      if (next.cvr?.cohort_partial != null && !('cvr' in clears)) {
        const { cohort_partial, ...restCvr } = next.cvr;
        clears.cvr = Object.keys(restCvr).length ? restCvr : null;
      }
      if (next.conditions?.cohort_conditions_vary != null && !('conditions' in clears)) {
        const { cohort_conditions_vary, ...restCond } = next.conditions;
        clears.conditions = restCond;
      }
    }
    set({ ...patch, ...clears });
  };
  const isDirty = field => dirtyFields?.has(field);

  const isCohort = roleOf(ev.party_id) === 'cohort';
  const shown = shownFields(eventFieldGroups(et, roleOf(ev.party_id), choices));
  const show = field => shown.has(field);
  // A stale count stays visible so it can still be cleared by hand.
  const showCount = show('count') || Boolean(ev.count);
  const showCoreFlags = show('inferred') || show('reused_nda') || show('scope_pivot_partial') || show('partial_signing');

  const countObj = ev.count || {};
  const countShown = shownFields(countFieldGroups(countObj.kind));
  const upfrontObj = ev.upfront || {};
  const otherScopeObj = ev.other_scope || {};
  const stockObj = ev.stock || {};
  const cvrObj = ev.cvr || {};
  const condObj = ev.conditions || {};
  const reaffirm = (checked, ref) => set(checked
    ? { reaffirms_prior: true, same_offer_as: ref || null, upfront: null, unpriced_basis: null, stock: null, cvr: null }
    : { reaffirms_prior: null, same_offer_as: null });
  const gcObj = ev.group_change || {};

  const fcell = (field, label, control, { spanAll = false, evidence = false, hint = undefined } = {}) => (
    <div key={field} className={['field-cell', spanAll && 'span-all', evidence && 'evidence-field', isDirty(field) && 'is-dirty'].filter(Boolean).join(' ')}>
      <Field label={fieldLabel(label, isDirty(field))} hint={hint}>{control}</Field>
      <FieldAuthor author={authors?.[field]} field={label} onOpenRevision={onOpenRevision}/>
    </div>
  );

  return <div className="field-grid">
    {fcell('quote', 'Quote',
      <Textarea value={text(ev.quote)} disabled={!editable} resize="none" className="resizable-textarea serif-textarea" rows={3} onChange={(_, d) => set({ quote: d.value })}/>,
      { spanAll: true, evidence: true, hint: 'Exact contiguous verbatim substring (1–30 words). Select text in the filing pane to fill quote and page.' })}
    {fcell('page', 'Page',
      <Input value={text(ev.page)} disabled={!editable} input={{ className: 'mono' }} placeholder="e.g. 31" onChange={(_, d) => set({ page: d.value })}/>)}
    {fcell('also_pages', 'Also pages',
      <CsvInput value={ev.also_pages} disabled={!editable} mono placeholder="e.g. 32, 35" onCommit={val => set({ also_pages: val })}/>)}

    {fcell('event_type', 'Event type',
      <Select value={et} disabled={!editable} onChange={(_, d) => setClearing({ event_type: d.value })}>
        <option value="">Select event type…</option>
        {(choices?.event_type || []).map(opt => <option key={opt} value={opt}>{choices?.event_type_labels?.[opt] ? `${choices.event_type_labels[opt]} (${opt})` : opt}</option>)}
      </Select>)}
    {fcell('party_id', 'Party',
      <Select value={text(ev.party_id)} disabled={!editable} onChange={(_, d) => setClearing({ party_id: d.value })}>
        <option value="">Select party…</option>
        <option value="target">target — Target</option>
        {parties.map(p => <option key={p.id} value={p.id}>{p.id} — {p.name} ({p.role})</option>)}
      </Select>)}

    {fcell('process_id', 'Process',
      <Select value={text(ev.process_id)} disabled={!editable} onChange={(_, d) => set({ process_id: d.value })}>
        <option value="">Select process…</option>
        {processes.map(p => <option key={p.id} value={p.id}>{p.id} (Process {p.process_num})</option>)}
      </Select>)}
    {et === 'round_opened'
      ? fcell('round_id', 'Round ID (r1, r2, …)',
          <Input value={text(ev.round_id)} disabled={!editable || roundIdLocked} input={{ className: 'mono' }} placeholder={nextRoundId} onChange={(_, d) => set(d.value ? { round_id: d.value.trim(), stage: null } : { round_id: null })}/>,
          { hint: roundIdLocked
              ? `Locked: still referenced by ${roundRefEvents.slice(0, 4).join(', ')}${roundRefEvents.length > 4 ? ` (+${roundRefEvents.length - 4} more)` : ''}. Move or remove those references first.`
              : 'Round identifier defined by this round_opened event.' })
      : fcell('round_id', 'Round (or Stage below)',
          <Select value={text(ev.round_id)} disabled={!editable} onChange={(_, d) => set(d.value ? { round_id: d.value, stage: null } : { round_id: null })}>
            <option value="">None (use stage)</option>
            {roundOptions.map(r => <option key={r.id} value={r.id}>{r.id} ({r.process_id} / Round {r.round_num ?? '?'})</option>)}
          </Select>)}
    {fcell('stage', 'Stage (mutually exclusive with Round)',
      <Select value={text(ev.stage)} disabled={!editable || roundIdLocked} onChange={(_, d) => set(d.value ? { stage: d.value, round_id: null } : { stage: null })}>
        <option value="">None (use round)</option>
        {(choices?.stage || ['pre', 'post']).map(s => <option key={s} value={s}>{s}</option>)}
      </Select>)}

    {fcell('date', 'Exact date (YYYY-MM-DD)',
      <Input value={text(ev.date)} disabled={!editable} input={{ className: 'mono' }} placeholder="YYYY-MM-DD" onChange={(_, d) => set(d.value ? { date: d.value, when: null, date_from: null, date_to: null } : { date: null })}/>,
      { hint: 'Exact-day shorthand; omit when/date_from/date_to.' })}
    {fcell('when', 'Imprecise timing (when)',
      <Input value={text(ev.when)} disabled={!editable} placeholder="e.g. Early May 2021" onChange={(_, d) => set(d.value ? { when: d.value, date: null } : { when: null })}/>)}
    {fcell('date_from', 'Date from',
      <Input value={text(ev.date_from)} disabled={!editable} input={{ className: 'mono' }} placeholder="YYYY-MM-DD" onChange={(_, d) => set({ date_from: d.value || null })}/>)}
    {fcell('date_to', 'Date to',
      <Input value={text(ev.date_to)} disabled={!editable} input={{ className: 'mono' }} placeholder="YYYY-MM-DD" onChange={(_, d) => set({ date_to: d.value || null })}/>)}

    {showCoreFlags && <div className="field-cell span-all checkbox-row">
      {show('inferred') && <Checkbox label="inferred" checked={Boolean(ev.inferred)} disabled={!editable} onChange={(_, d) => set({ inferred: Boolean(d.checked), ...(d.checked ? {} : { inferred_basis: null }) })}/>}
      {show('reused_nda') && <Checkbox label="reused_nda" checked={Boolean(ev.reused_nda)} disabled={!editable} onChange={(_, d) => set({ reused_nda: Boolean(d.checked) })}/>}
      {show('scope_pivot_partial') && <Checkbox label="scope_pivot_partial" checked={Boolean(ev.scope_pivot_partial)} disabled={!editable} onChange={(_, d) => set({ scope_pivot_partial: Boolean(d.checked) })}/>}
      {show('partial_signing') && <Checkbox label="partial_signing (non-whole-company signing)" checked={Boolean(ev.partial_signing)} disabled={!editable}
        onChange={(_, d) => set({ partial_signing: Boolean(d.checked) })}/>}
    </div>}

    {fcell('note', 'Note',
      <Textarea value={text(ev.note)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ note: d.value || null })}/>,
      { spanAll: true })}

    {showCount && <fieldset className="payload-group span-all">
      <legend>Cohort count</legend>
      <div className="field-grid compact-grid">
        {fcell('count', 'Count kind',
          <Select value={text(countObj.kind)} disabled={!editable} onChange={(_, d) => set({ count: d.value ? { ...countObj, kind: d.value, ...hiddenFieldClears(countObj, countFieldGroups(d.value)) } : null })}>
            <option value="">None</option>
            {(choices?.count_kind || []).map(k => <option key={k} value={k}>{k}</option>)}
          </Select>)}
        {countShown.has('lo') && <>
          <div className="field-cell"><Field label="lo"><NumberInput integer value={countObj.lo} disabled={!editable} onCommit={val => setNested('count', { lo: val })}/></Field></div>
          <div className="field-cell"><Field label="hi"><NumberInput integer value={countObj.hi} disabled={!editable} onCommit={val => setNested('count', { hi: val })}/></Field></div>
        </>}
        {countShown.has('n') && <div className="field-cell"><Field label="n"><NumberInput integer value={countObj.n} disabled={!editable} onCommit={val => setNested('count', { n: val })}/></Field></div>}
        <div className="field-cell"><Field label="raw_phrase"><Input value={text(countObj.raw_phrase)} disabled={!editable} onChange={(_, d) => setNested('count', { raw_phrase: d.value || null })}/></Field></div>
        <div className="field-cell span-all"><Field label="named_ids" hint="Separately-tracked named bidders included inside this gross cohort count."><CsvInput value={countObj.named_ids} disabled={!editable} mono placeholder="b1, b2" onCommit={val => setNested('count', { named_ids: val })}/></Field></div>
      </div>
    </fieldset>}

    {(show('from_cohorts') || show('outside_cohorts')) && <fieldset className="payload-group span-all">
      <legend>Cohort linking</legend>
      <div className="field-grid compact-grid">
        {show('from_cohorts') && fcell('from_cohorts', 'from_cohorts (cohort IDs)',
          <CsvInput value={ev.from_cohorts} disabled={!editable} mono placeholder="c1, c2" onCommit={val => set({ from_cohorts: val, ...(val ? { outside_cohorts: null } : {}) })}/>,
          { hint: cohorts.length ? `Available cohorts: ${cohorts.map(c => `${c.id} (${c.name})`).join(', ')}` : 'Cohort party IDs (c*).' })}
        {show('outside_cohorts') && <div className="field-cell checkbox-row">
          <Checkbox label="outside_cohorts" checked={Boolean(ev.outside_cohorts)} disabled={!editable} onChange={(_, d) => set({ outside_cohorts: Boolean(d.checked), ...(d.checked ? { from_cohorts: null } : {}) })}/>
        </div>}
      </div>
    </fieldset>}

    {show('round_num') && <fieldset className="payload-group span-all">
      <legend>Round opening metadata</legend>
      <div className="field-grid compact-grid">
        {fcell('round_num', 'round_num',
          <NumberInput integer value={ev.round_num} disabled={!editable} onCommit={val => set({ round_num: val })}/>)}
        {fcell('opening_trigger', 'opening_trigger',
          <Select value={text(ev.opening_trigger)} disabled={!editable} onChange={(_, d) => set({ opening_trigger: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.opening_trigger || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
          </Select>)}
        {fcell('finality', 'finality',
          <Select value={text(ev.finality)} disabled={!editable} onChange={(_, d) => set({ finality: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.finality || []).map(opt => <option key={opt} value={opt}>{choices?.finality_labels?.[opt] || opt}</option>)}
          </Select>)}
        {fcell('invited_ids', 'invited_ids',
          <CsvInput value={ev.invited_ids} disabled={!editable} mono placeholder="b1, b2, c1" onCommit={val => set({ invited_ids: val })}/>)}
        {fcell('excluded_ids', 'excluded_ids',
          <CsvInput value={ev.excluded_ids} disabled={!editable} mono placeholder="b3" onCommit={val => set({ excluded_ids: val })}/>)}
      </div>
    </fieldset>}

    {show('request_id') && (requests.length > 0 || ev.request_id) && fcell('request_id', 'Original bid request',
      <Select value={text(ev.request_id)} disabled={!editable} onChange={(_, d) => set({ request_id: d.value || null })}>
        <option value="">{et === 'stage_admission' || ev.uninvited ? 'No request link' : 'Use the unique match'}</option>
        {ev.request_id && !requests.some(r => r.id === ev.request_id) && <option value={ev.request_id}>{ev.request_id} · check link</option>}
        {requests.map(r => <option key={r.id} value={r.id}>{r.id} · {r.due_date || r.due_date_text} · {r.recipient_party_ids?.length === 0 ? 'recipients unknown' : r.recipient_party_ids?.join(', ') || 'all eligible'}</option>)}
      </Select>)}

    {show('due_date') && <fieldset className="payload-group span-all">
      <legend>Deadline details</legend>
      <div className="field-grid compact-grid">
        {fcell('due_date', 'due_date',
          <Input value={text(ev.due_date)} disabled={!editable} input={{ className: 'mono' }} placeholder="YYYY-MM-DD" onChange={(_, d) => set({ due_date: d.value || null })}/>)}
        {fcell('due_date_text', 'due_date_text',
          <Input value={text(ev.due_date_text)} disabled={!editable} onChange={(_, d) => set({ due_date_text: d.value || null })}/>)}
        {fcell('recipient_party_ids', 'Recipients (party IDs)',
          <CsvInput value={ev.recipient_party_ids} disabled={!editable || ev.recipient_party_ids?.length === 0} mono
            placeholder={ev.recipient_party_ids?.length === 0 ? 'Unknown' : et === 'deadline_set' ? 'All eligible bidders' : 'Same as earlier request'}
            onCommit={val => set({ recipient_party_ids: val })}/>)}
        <Checkbox label="Recipients unknown" disabled={!editable} checked={ev.recipient_party_ids?.length === 0}
          onChange={(_, d) => set({ recipient_party_ids: d.checked ? [] : null })}/>
        {show('prior_due_date') && fcell('prior_due_date', 'Prior due date',
          <Input value={text(ev.prior_due_date)} disabled={!editable} input={{ className: 'mono' }} placeholder="YYYY-MM-DD" onChange={(_, d) => set({ prior_due_date: d.value || null })}/>)}
      </div>
    </fieldset>}

    {show('deadline_outcome') && <fieldset className="payload-group span-all">
      <legend>Deadline outcome</legend>
      <div className="field-grid compact-grid">
        {fcell('deadline_outcome', 'deadline_outcome',
          <Select value={text(ev.deadline_outcome)} disabled={!editable} onChange={(_, d) => set({ deadline_outcome: d.value || null, ...(d.value === 'extended_late_bid' ? {} : { last_late_bid_date: null }) })}>
            <option value="">Select…</option>
            {(choices?.deadline_outcome || []).map(opt => <option key={opt} value={opt}>{choices?.deadline_outcome_labels?.[opt] || opt}</option>)}
          </Select>)}
        {(ev.deadline_outcome === 'extended_late_bid' || ev.last_late_bid_date) && fcell('last_late_bid_date', 'Last accepted late bid',
          <Input value={text(ev.last_late_bid_date)} disabled={!editable} input={{ className: 'mono' }} placeholder="YYYY-MM-DD" onChange={(_, d) => set({ last_late_bid_date: d.value || null })}/>)}
      </div>
    </fieldset>}

    {show('exit_reason') && <fieldset className="payload-group span-all">
      <legend>Exit details</legend>
      <div className="field-grid compact-grid">
        {fcell('exit_reason', 'exit_reason',
          <Select value={text(ev.exit_reason)} disabled={!editable} onChange={(_, d) => set({ exit_reason: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.exit_reason || []).map(opt => <option key={opt} value={opt}>{choices?.exit_reason_labels?.[opt] || opt}</option>)}
          </Select>)}
        {show('inferred_basis') && (ev.inferred || ev.inferred_basis) && fcell('inferred_basis', 'inferred_basis',
          <Select value={text(ev.inferred_basis)} disabled={!editable} onChange={(_, d) => set({ inferred_basis: d.value || null })}>
            <option value="">None</option>
            {(choices?.inferred_basis || []).filter(opt => choices.basis_event_type[opt] === et).map(opt => <option key={opt} value={opt}>{opt}</option>)}
          </Select>)}
      </div>
    </fieldset>}

    {show('conditions') && <fieldset className="payload-group span-all">
      <legend>Bid terms, commitment cues &amp; conditions</legend>
      <div className="field-grid compact-grid">
        {show('reaffirms_prior') && <Checkbox label="Reaffirm the standing offer" checked={Boolean(ev.reaffirms_prior)} disabled={!editable} onChange={(_, d) => reaffirm(Boolean(d.checked), ev.same_offer_as)}/>}
        {(ev.reaffirms_prior || ev.same_offer_as) && show('same_offer_as') && fcell('same_offer_as', 'Earlier offer (if ambiguous)',
          <Select value={text(ev.same_offer_as)} disabled={!editable} onChange={(_, d) => reaffirm(true, d.value)}>
            <option value="">None</option>
            {earlier.filter(other => WHOLE_BID_TYPES.has(other.event_type) && other.party_id === ev.party_id).map(other => (
              <option key={other.id} value={other.id}>{other.id} · {other.date || other.when || ''} · {other.party_id}</option>
            ))}
          </Select>)}
        {fcell('alternative_to', 'alternative_to',
          <Select value={text(ev.alternative_to)} disabled={!editable} onChange={(_, d) => set({ alternative_to: d.value || null })}>
            <option value="">None</option>
            {earlier.filter(other => BID_TYPES.has(other.event_type) && other.party_id === ev.party_id && other.round_id === ev.round_id && other.stage === ev.stage).map(other => (
              <option key={other.id} value={other.id}>{other.id} · {other.date || other.when || ''} · {other.party_id}</option>
            ))}
          </Select>)}

        {show('other_scope') && <>
          <div className="field-cell"><Field label="other_scope.scope"><Input value={text(otherScopeObj.scope)} disabled={!editable} onChange={(_, d) => setNested('other_scope', { scope: d.value || null })}/></Field></div>
          <div className="field-cell"><Field label="other_scope.consideration"><Input value={text(otherScopeObj.consideration)} disabled={!editable} onChange={(_, d) => setNested('other_scope', { consideration: d.value || null })}/></Field></div>
        </>}
        {!ev.reaffirms_prior && <>
        {show('upfront') && <>
          {fcell('upfront', 'Upfront price kind',
            <Select value={text(upfrontObj.kind)} disabled={!editable} onChange={(_, d) => set({ upfront: d.value ? { kind: d.value } : null, ...(d.value ? { unpriced_basis: null } : {}) })}>
              <option value="">None (unpriced / inherited)</option>
              {(choices?.upfront_kind || []).map(k => <option key={k} value={k}>{k}</option>)}
            </Select>)}
          {upfrontObj.kind === 'point' && <div className="field-cell"><Field label="upfront.val"><NumberInput value={upfrontObj.val} disabled={!editable} onCommit={val => setNested('upfront', { val })}/></Field></div>}
          {(upfrontObj.kind === 'range' || upfrontObj.kind === 'lower_bound') && <div className="field-cell"><Field label="upfront.lo"><NumberInput value={upfrontObj.lo} disabled={!editable} onCommit={val => setNested('upfront', { lo: val })}/></Field></div>}
          {(upfrontObj.kind === 'range' || upfrontObj.kind === 'upper_bound') && <div className="field-cell"><Field label="upfront.hi"><NumberInput value={upfrontObj.hi} disabled={!editable} onCommit={val => setNested('upfront', { hi: val })}/></Field></div>}
          {fcell('unpriced_basis', 'unpriced_basis',
            <Select value={text(ev.unpriced_basis)} disabled={!editable} onChange={(_, d) => set({ unpriced_basis: d.value || null, ...(d.value ? { upfront: null } : {}) })}>
              <option value="">None</option>
              {(choices?.unpriced_basis || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
            </Select>)}
        </>}

        {fcell('stock', 'Stock kind',
          <Select value={text(stockObj.kind)} disabled={!editable} onChange={(_, d) => set({ stock: d.value ? { kind: d.value } : null })}>
            <option value="">None (inherited)</option>
            {(choices?.stock_kind || []).map(k => <option key={k} value={k}>{k}</option>)}
          </Select>)}
        {stockObj.kind === 'exact' && <div className="field-cell"><Field label="stock.pct (0–100)"><NumberInput value={stockObj.pct} disabled={!editable} onCommit={val => setNested('stock', { pct: val })}/></Field></div>}
        {stockObj.kind === 'range' && <>
          <div className="field-cell"><Field label="stock.lo"><NumberInput value={stockObj.lo} disabled={!editable} onCommit={val => setNested('stock', { lo: val })}/></Field></div>
          <div className="field-cell"><Field label="stock.hi"><NumberInput value={stockObj.hi} disabled={!editable} onCommit={val => setNested('stock', { hi: val })}/></Field></div>
        </>}

        <div className="field-cell"><Field label="cvr.max_value"><NumberInput value={cvrObj.max_value} disabled={!editable} onCommit={val => setNested('cvr', { max_value: val, unquantified: null })}/></Field></div>
        <div className="field-cell"><Field label="cvr.terms"><Input value={text(cvrObj.terms)} disabled={!editable} onChange={(_, d) => setNested('cvr', { terms: d.value || null })}/></Field></div>
        <div className="field-cell span-all checkbox-row">
          <Checkbox label="cvr.unquantified" checked={Boolean(cvrObj.unquantified)} disabled={!editable} onChange={(_, d) => setNested('cvr', { unquantified: Boolean(d.checked), ...(d.checked ? { max_value: null } : {}) })}/>
          {isCohort && <Checkbox label="cvr.cohort_partial" checked={Boolean(cvrObj.cohort_partial)} disabled={!editable} onChange={(_, d) => setNested('cvr', { cohort_partial: Boolean(d.checked) })}/>}
        </div>

        </>}
        <div className="field-cell span-all checkbox-row">
          <Checkbox label="has_agreement_markup" checked={Boolean(ev.has_agreement_markup)} disabled={!editable} onChange={(_, d) => set({ has_agreement_markup: Boolean(d.checked) })}/>
          <Checkbox label="uninvited" checked={Boolean(ev.uninvited)} disabled={!editable} onChange={(_, d) => set({ uninvited: Boolean(d.checked) })}/>
          <Checkbox label="markup_withdrawn" checked={Boolean(ev.markup_withdrawn)} disabled={!editable} onChange={(_, d) => set({ markup_withdrawn: Boolean(d.checked) })}/>
          {show('mixed_cohort_formality') && <Checkbox label="mixed_cohort_formality" checked={Boolean(ev.mixed_cohort_formality)} disabled={!editable} onChange={(_, d) => set({ mixed_cohort_formality: Boolean(d.checked) })}/>}
        </div>

        <div className="field-cell"><Field label="conditions.due_diligence">
          <Select value={text(condObj.due_diligence)} disabled={!editable} onChange={(_, d) => setNested('conditions', { due_diligence: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.due_diligence || []).map(v => <option key={v} value={v}>{choices?.due_diligence_labels?.[v] || v} ({v})</option>)}
          </Select>
        </Field></div>
        <div className="field-cell"><Field label="conditions.financing">
          <Select value={text(condObj.financing)} disabled={!editable} onChange={(_, d) => setNested('conditions', { financing: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.financing || []).map(v => <option key={v} value={v}>{choices?.financing_labels?.[v] || v} ({v})</option>)}
          </Select>
        </Field></div>
        <div className="field-cell"><Field label="conditions.regulatory">
          <Select value={text(condObj.regulatory)} disabled={!editable} onChange={(_, d) => setNested('conditions', { regulatory: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.regulatory || []).map(v => <option key={v} value={v}>{choices?.regulatory_labels?.[v] || v} ({v})</option>)}
          </Select>
        </Field></div>
        <div className="field-cell"><Field label="conditions.exclusivity">
          <Select value={text(condObj.exclusivity)} disabled={!editable} onChange={(_, d) => setNested('conditions', { exclusivity: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.exclusivity || []).map(v => <option key={v} value={v}>{choices?.exclusivity_labels?.[v] || v} ({v})</option>)}
          </Select>
        </Field></div>
        <div className="field-cell span-all checkbox-row">
          <Checkbox label="antitrust" checked={Boolean(condObj.antitrust)} disabled={!editable} onChange={(_, d) => setNested('conditions', { antitrust: Boolean(d.checked) })}/>
          <Checkbox label="diligence_2wk_plus" checked={Boolean(condObj.diligence_2wk_plus)} disabled={!editable} onChange={(_, d) => setNested('conditions', { diligence_2wk_plus: Boolean(d.checked) })}/>
          <Checkbox label="reprice_or_walkaway" checked={Boolean(condObj.reprice_or_walkaway)} disabled={!editable} onChange={(_, d) => setNested('conditions', { reprice_or_walkaway: Boolean(d.checked) })}/>
          <Checkbox label="docs_only_remaining" checked={Boolean(condObj.docs_only_remaining)} disabled={!editable} onChange={(_, d) => setNested('conditions', { docs_only_remaining: Boolean(d.checked) })}/>
          {isCohort && <Checkbox label="cohort_conditions_vary" checked={Boolean(condObj.cohort_conditions_vary)} disabled={!editable} onChange={(_, d) => setNested('conditions', { cohort_conditions_vary: Boolean(d.checked) })}/>}
        </div>
      </div>
    </fieldset>}

    {show('group_change') && <fieldset className="payload-group span-all">
      <legend>Bidding group change</legend>
      <div className="field-grid compact-grid">
        <div className="field-cell"><Field label="action">
          <Select value={text(gcObj.action)} disabled={!editable} onChange={(_, d) => setNested('group_change', { action: d.value || null })}>
            <option value="">Select…</option>
            {(choices?.group_change_action || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
          </Select>
        </Field></div>
        <div className="field-cell"><Field label="from_party_ids"><CsvInput value={gcObj.from_party_ids} disabled={!editable} mono placeholder="b1, b2" onCommit={val => setNested('group_change', { from_party_ids: val })}/></Field></div>
        <div className="field-cell"><Field label="to_party_ids"><CsvInput value={gcObj.to_party_ids} disabled={!editable} mono placeholder="b3" onCommit={val => setNested('group_change', { to_party_ids: val })}/></Field></div>
      </div>
    </fieldset>}

    {show('activist_stance') && fcell('activist_stance', 'activist_stance',
      <Select value={text(ev.activist_stance)} disabled={!editable} onChange={(_, d) => set({ activist_stance: d.value || null })}>
        <option value="">Select…</option>
        {(choices?.activist_stance || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
      </Select>)}

    {show('exclusivity_action') && <>
      {fcell('exclusivity_action', 'exclusivity_action',
        <Select value={text(ev.exclusivity_action)} disabled={!editable} onChange={(_, d) => set({ exclusivity_action: d.value || null })}>
          <option value="">Select…</option>
          {(choices?.exclusivity_action || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
        </Select>)}
      {fcell('exclusivity_days', 'exclusivity_days',
        <NumberInput integer value={ev.exclusivity_days} disabled={!editable} onCommit={val => set({ exclusivity_days: val })}/>)}
    </>}

    {show('info_kind') && <>
      {fcell('info_kind', 'info_kind',
        <Select value={text(ev.info_kind)} disabled={!editable} onChange={(_, d) => set({ info_kind: d.value || null })}>
          <option value="">Select…</option>
          {(choices?.info_kind || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
        </Select>)}
      {fcell('recipient_party_ids', 'recipient_party_ids',
        <CsvInput value={ev.recipient_party_ids} disabled={!editable} mono placeholder="b1, b2" onCommit={val => set({ recipient_party_ids: val })}/>)}
      {fcell('excluded_party_ids', 'excluded_party_ids',
        <CsvInput value={ev.excluded_party_ids} disabled={!editable} mono placeholder="b3" onCommit={val => set({ excluded_party_ids: val })}/>)}
    </>}

    {show('material_kind') && fcell('material_kind', 'material_kind',
      <Select value={text(ev.material_kind)} disabled={!editable} onChange={(_, d) => set({ material_kind: d.value || null })}>
        <option value="">Select…</option>
        {(choices?.material_kind || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
      </Select>)}
  </div>;
}

export function EventsTab({ deal, selectedId, onSelect, onShowFiling, onOpenQuestion, onStep, onAdd, onMove, onDelete, onEdit, onReview, editable, dirtyFor, reviewDirty, trace }) {
  const docEvents = deal.doc?.events || [];
  const derivedEvents = deal.derived?.events || [];
  const items = useMemo(() => buildInterleavedEvents(docEvents, derivedEvents), [docEvents, derivedEvents]);
  const partyMap = useMemo(() => new Map((deal.doc?.parties || []).map(p => [p.id, p])), [deal.doc?.parties]);
  const derivedById = useMemo(() => new Map(derivedEvents.map(d => [d.event_id, d])), [derivedEvents]);
  const bidById = useMemo(() => new Map((deal.derived?.bids || []).map(b => [b.event_id, b])), [deal.derived?.bids]);

  const valIssuesByEvent = useMemo(() => {
    const map = new Map();
    const push = (eid, issue) => {
      if (!eid) return;
      if (!map.has(eid)) map.set(eid, []);
      map.get(eid).push(issue);
    };
    for (const err of deal.validation?.mechanical_errors || []) push(err.event_id, { ...err, severity: 'error' });
    for (const warn of deal.validation?.semantic_warnings || []) push(warn.event_id, { ...warn, severity: 'warning' });
    for (const flag of deal.derived?.audit_flags || []) {
      const sev = text(flag.code).startsWith('block.') ? 'error' : flag.priority === 'high' ? 'warning' : 'info';
      push(flag.event_id, { severity: sev, code: flag.code, message: flag.message });
    }
    return map;
  }, [deal.validation, deal.derived?.audit_flags]);

  const selectedItem = items.find(it => it.id === selectedId) || items[0] || null;
  const realIndex = selectedItem?.kind === 'real' ? docEvents.findIndex(ev => ev.id === selectedItem.id) : -1;
  const editorRef = useRef(null), listRef = useRef(null);
  useEffect(() => { if (editorRef.current) editorRef.current.scrollTop = 0; }, [selectedItem?.id]);
  useRevealSelected(listRef, '.event-item.selected', '.event-list', selectedItem?.id);

  const labels = deal.choices?.event_type_labels || {};
  const syntheticCount = items.length - docEvents.length;

  return <SplitPane className="ledger-layout" name="Event list and editor" storageKey="ledger" mobileStack mobileDefaultSize={128} defaultSize={270} minStart={150} minEnd={360}>
    <div className="record-list" ref={listRef}>
      <div className="section-head">
        <h2>Events</h2>
        <span className="head-count mono">{count(docEvents.length, 'event')}{syntheticCount > 0 ? ` + ${syntheticCount} auto` : ''}</span>
        {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={() => onAdd('events')}>Add</Button>}
      </div>
      <div className="event-list">
        {items.length
          ? items.map(item => {
              const issues = item.kind === 'real' ? (valIssuesByEvent.get(item.id) || []) : [];
              const hasError = issues.some(i => i.severity === 'error');
              return <EventSummary
                key={item.id}
                item={item}
                selected={item.id === selectedItem?.id}
                partyMap={partyMap}
                labels={labels}
                derivedEvent={derivedById.get(item.id)}
                derivedBid={bidById.get(item.id)}
                quote={item.kind === 'real' ? deal.event_quotes?.[item.id] : null}
                review={item.kind === 'real' ? deal.row_review?.[item.id] : null}
                hasError={hasError}
                trace={item.kind === 'real' ? trace : null}
                onClick={() => onSelect(item.id)}
              />;
            })
          : <Empty>No events in this ledger. Add the first event to begin.</Empty>}
      </div>
    </div>
    <div className="record-editor" ref={editorRef}>
      {!selectedItem ? <Empty>Select an event or add a new one.</Empty>
        : selectedItem.kind === 'synthetic' ? <SyntheticInspector derivedEvent={selectedItem.derived} onJumpEvent={onSelect}/>
        : (() => {
            const ev = selectedItem.ev;
            const quote = deal.event_quotes?.[ev.id] || null;
            const review = deal.row_review?.[ev.id] || { status: 'unreviewed' };
            const reviewTouched = reviewDirty(ev.id);
            const partyName = ev.party_id === 'target' ? 'Target' : (partyMap.get(ev.party_id)?.name || ev.party_id || '');
            const linkedQuestions = (deal.doc?.questions || []).filter(q => Array.isArray(q.event_ids) && q.event_ids.includes(ev.id));
            return <>
              <div className="editor-head">
                <div>
                  <h2><span className="record-id mono">{ev.id}</span> {labels[ev.event_type] || ev.event_type || 'event'}</h2>
                  <p><span className="mono">{ev.date || ev.when || 'Date unstated'}</span>{partyName ? ` · ${partyName}` : ''}</p>
                </div>
                <div className="editor-nav">
                  <Button appearance="subtle" className="icon-button" aria-label="Previous event" icon={<ArrowUpIcon size={16}/>} disabled={realIndex <= 0} onClick={() => onStep(-1)}/>
                  <Button appearance="subtle" className="icon-button" aria-label="Next event" icon={<ArrowDownIcon size={16}/>} disabled={realIndex < 0 || realIndex >= docEvents.length - 1} onClick={() => onStep(1)}/>
                </div>
              </div>
              {review.pending && <Message type="warning" title="This review mark is pending until the calculations can be checked again."/>}
              <RecordActions editable={editable} canUp={realIndex > 0} canDown={realIndex >= 0 && realIndex < docEvents.length - 1}
                onUp={() => onMove('events', ev.id, -1)} onDown={() => onMove('events', ev.id, 1)}
                onClone={() => onAdd('events', ev.id)} onDelete={() => onDelete('events', ev.id)}/>
              <SourceSummary ev={ev} quote={quote} onShowFiling={onShowFiling}/>
              <DerivedStrip derivedEvent={derivedById.get(ev.id)} derivedBid={bidById.get(ev.id)} readings={deal.choices?.readings} onJumpEvent={onSelect}/>
              <Issues key={ev.id} issues={valIssuesByEvent.get(ev.id)} pageHint={deal.pages_reliable ? quote?.page_hint : null}/>
              <EventEditorForm deal={deal} ev={ev} choices={deal.choices} editable={editable} dirtyFields={dirtyFor('events', ev.id)} authors={trace?.authors?.[ev.id]} onEdit={onEdit} onOpenRevision={trace?.onOpenRevision}/>
              {linkedQuestions.length > 0 && <div className="reference-links">
                <span className="reference-label">Linked questions</span>
                {linkedQuestions.map(q => <Button key={q.id} appearance="subtle" className="link-button" onClick={() => onOpenQuestion(q.id)}>
                  <span className="mono">{q.id}</span>{' · '}{compact(q.question, 64)}
                </Button>)}
              </div>}
              <section className="review-box">
                <h3>Event review</h3>
                <div className="review-fields">
                  <Field label={fieldLabel('Status', reviewTouched.has('status'))} className={reviewTouched.has('status') ? 'is-dirty' : ''} hint="Records a reader’s judgment; it does not certify that the filing is complete.">
                    <Select value={review.status || 'unreviewed'} disabled={!editable} onChange={(_, data) => onReview(ev.id, data.value)}>
                      <option value="unreviewed">Unreviewed</option>
                      <option value="reviewed">Reviewed</option>
                      <option value="needs_decision">Needs decision</option>
                    </Select>
                  </Field>
                </div>
              </section>
              {trace && <Comments key={ev.id} trace={trace} target={{ kind: 'row', sheet: 'events', uid: ev.id }}/>}
            </>;
          })()}
    </div>
  </SplitPane>;
}

export function PartiesTab({ deal, selectedId, onSelect, onAdd, onMove, onDelete, onEdit, editable, onJumpEvent, dirtyFor, trace }) {
  const parties = deal.doc?.parties || [];
  const selected = parties.find(p => p.id === selectedId) || parties[0] || null;
  const index = parties.findIndex(p => p.id === selected?.id);
  const derivedByParty = useMemo(() => new Map((deal.derived?.parties || []).map(p => [p.party_id, p])), [deal.derived?.parties]);
  const editorRef = useRef(null), listRef = useRef(null);
  useEffect(() => { if (editorRef.current) editorRef.current.scrollTop = 0; }, [selected?.id]);
  useRevealSelected(listRef, '.sheet-item.selected', null, selected?.id);

  const partyEvents = useMemo(
    () => selected ? (deal.doc?.events || []).filter(ev => ev.party_id === selected.id) : [],
    [deal.doc?.events, selected?.id],
  );
  const derivedParty = selected ? derivedByParty.get(selected.id) : null;
  const dirty = selected ? dirtyFor('parties', selected.id) : new Set();
  const authors = selected ? trace?.authors?.[selected.id] : null;
  const set = patch => onEdit('parties', selected.id, patch);
  const shown = shownFields(partyFieldGroups(selected?.role, selected?.bidder_type));

  return <div className="other-sheet">
    <div className="section-head">
      <h2>Parties</h2>
      <span className="head-count mono">{count(parties.length, 'party')}</span>
      {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={() => onAdd('parties')}>Add party</Button>}
    </div>
    <SplitPane className="sheet-body" name="Parties list and editor" storageKey="sheet.parties" mobileStack mobileDefaultSize={96} defaultSize={240} minStart={150} minEnd={360}>
      <div className="sheet-list" ref={listRef}>
        {parties.map(party => {
          const dp = derivedByParty.get(party.id);
          const sub = [party.role, party.bidder_type, dp?.whole_bid_count ? `${dp.whole_bid_count} bids` : ''].filter(Boolean).join(' · ');
          return <button key={party.id} type="button" className={`sheet-item ${party.id === selected?.id ? 'selected' : ''}`} onClick={() => onSelect('parties', party.id)}>
            <span className="sheet-item-head"><strong className="mono">{party.id} · {party.name}</strong><RowMarks trace={trace} uid={party.id}/></span>
            <span className="sheet-item-body">{sub}</span>
          </button>;
        })}
        {!parties.length && <Empty>No parties recorded.</Empty>}
      </div>
      <div className="sheet-editor" ref={editorRef}>
        {selected ? <>
          <div className="editor-head">
            <h3><span className="mono">{selected.id}</span> · {selected.name || 'New party'}</h3>
          </div>
          <RecordActions editable={editable} canUp={index > 0} canDown={index < parties.length - 1}
            onUp={() => onMove('parties', selected.id, -1)} onDown={() => onMove('parties', selected.id, 1)}
            onDelete={() => onDelete('parties', selected.id)}/>
          {derivedParty && <div className="derived-strip">
            <span className="derived-strip-tag mono">Derived</span>
            <dl className="derived-strip-grid">
              <div><dt>Whole bids</dt><dd className="mono">{derivedParty.whole_bid_count ?? 0}</dd></div>
              <div><dt>Formal (T1)</dt><dd className="mono">{derivedParty.formal_bid_count_t1 ?? 0}</dd></div>
              <div><dt>Other-scope</dt><dd className="mono">{derivedParty.other_scope_bid_count ?? 0}</dd></div>
              {derivedParty.is_acquirer ? <div><dt>Winner</dt><dd className="mono">Acquirer</dd></div> : null}
            </dl>
          </div>}
          <div className="field-grid">
            <div className={`field-cell ${dirty.has('name') ? 'is-dirty' : ''}`}>
              <Field label={fieldLabel('Name', dirty.has('name'))}><Input value={text(selected.name)} disabled={!editable} onChange={(_, d) => set({ name: d.value })}/></Field>
              <FieldAuthor author={authors?.name} field="Name" onOpenRevision={trace?.onOpenRevision}/>
            </div>
            <div className={`field-cell ${dirty.has('role') ? 'is-dirty' : ''}`}>
              <Field label={fieldLabel('Role', dirty.has('role'))}>
                <Select value={text(selected.role)} disabled={!editable} onChange={(_, d) => set({ role: d.value, ...hiddenFieldClears(selected, partyFieldGroups(d.value, selected.bidder_type)) })}>
                  {(deal.choices?.role || []).map(r => <option key={r} value={r}>{r}</option>)}
                </Select>
              </Field>
              <FieldAuthor author={authors?.role} field="Role" onOpenRevision={trace?.onOpenRevision}/>
            </div>
            {shown.has('bidder_type') && <div className={`field-cell ${dirty.has('bidder_type') ? 'is-dirty' : ''}`}>
              <Field label={fieldLabel('Bidder type', dirty.has('bidder_type'))}>
                <Select value={text(selected.bidder_type)} disabled={!editable} onChange={(_, d) => { const nextType = d.value || null; set({ bidder_type: nextType, ...hiddenFieldClears(selected, partyFieldGroups(selected.role, nextType)) }); }}>
                  <option value="">Select…</option>
                  {(deal.choices?.bidder_type || []).map(t => <option key={t} value={t}>{deal.choices?.bidder_type_labels?.[t] || t}</option>)}
                </Select>
              </Field>
            </div>}
            <div className={`field-cell ${dirty.has('ownership') ? 'is-dirty' : ''}`}>
              <Field label={fieldLabel('Ownership', dirty.has('ownership'))}>
                <Select value={text(selected.ownership)} disabled={!editable} onChange={(_, d) => set({ ownership: d.value || null })}>
                  <option value="">Unstated</option>
                  {(deal.choices?.ownership || []).map(o => <option key={o} value={o}>{o}</option>)}
                </Select>
              </Field>
            </div>
            <div className="field-cell span-all checkbox-row">
              {shown.has('scope_only_partial') && <Checkbox label="scope_only_partial" checked={Boolean(selected.scope_only_partial)} disabled={!editable} onChange={(_, d) => set({ scope_only_partial: Boolean(d.checked) })}/>}
              <Checkbox label="non_us" checked={Boolean(selected.non_us)} disabled={!editable} onChange={(_, d) => set({ non_us: Boolean(d.checked) })}/>
            </div>
            <div className="field-cell"><Field label="Aliases (comma-separated)"><CsvInput value={selected.aliases} disabled={!editable} onCommit={val => set({ aliases: val })}/></Field></div>
            <div className="field-cell"><Field label="Advisers (comma-separated)"><CsvInput value={selected.advisers} disabled={!editable} onCommit={val => set({ advisers: val })}/></Field></div>
            {shown.has('type_bound_note') && <div className="field-cell"><Field label="type_bound_note"><Input value={text(selected.type_bound_note)} disabled={!editable} onChange={(_, d) => set({ type_bound_note: d.value || null })}/></Field></div>}
            <div className="field-cell span-all"><Field label="Note"><Textarea value={text(selected.note)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ note: d.value || null })}/></Field></div>
          </div>
          {partyEvents.length > 0 && <div className="reference-links">
            <span className="reference-label">Events ({partyEvents.length})</span>
            {partyEvents.map(ev => <Button key={ev.id} appearance="subtle" className="link-button" onClick={() => onJumpEvent(ev.id)}>
              <span className="mono">{ev.id}</span>{' '}{ev.date || ev.when || ''} · {deal.choices?.event_type_labels?.[ev.event_type] || ev.event_type}
            </Button>)}
          </div>}
          {trace && <Comments key={`parties:${selected.id}`} trace={trace} target={{ kind: 'row', sheet: 'parties', uid: selected.id }}/>}
        </> : <Empty>Select a party or add one.</Empty>}
      </div>
    </SplitPane>
  </div>;
}

export function RoundsTab({ deal, selectedId, onSelect, onJumpEvent }) {
  const rounds = deal.derived?.rounds || [];
  const selected = rounds.find(r => r.round_id === selectedId) || rounds[0] || null;
  const openEventsByRound = useMemo(() => {
    const map = new Map();
    for (const ev of deal.doc?.events || []) {
      if (ev.event_type === 'round_opened' && ev.round_id && !map.has(ev.round_id)) map.set(ev.round_id, ev);
    }
    return map;
  }, [deal.doc?.events]);
  const editorRef = useRef(null), listRef = useRef(null);
  useEffect(() => { if (editorRef.current) editorRef.current.scrollTop = 0; }, [selected?.round_id]);
  useRevealSelected(listRef, '.sheet-item.selected', null, selected?.round_id);

  const openEvent = selected ? openEventsByRound.get(selected.round_id) : null;
  const details = selected ? [
    ['Opening trigger', selected.opening_trigger],
    ['Max live in round', selected.live_max_hi],
    ['Who was in', selected.who_was_in],
    ['Invited IDs', selected.invited_party_ids],
    ['Due dates', selected.due_dates],
    ['Due dates reached', selected.due_dates_reached],
    ['Bidders who bid', selected.bidders_bid],
    ['Note', selected.how_opened],
  ].filter(([, v]) => v != null && text(v).trim() !== '') : [];

  return <div className="other-sheet">
    <div className="section-head">
      <h2>Rounds</h2>
      <span className="head-count mono">{count(rounds.length, 'derived round')}</span>
    </div>
    <SplitPane className="sheet-body" name="Rounds list and inspector" storageKey="sheet.rounds" mobileStack mobileDefaultSize={96} defaultSize={240} minStart={150} minEnd={360}>
      <div className="sheet-list" ref={listRef}>
        {rounds.map(rnd => <button key={rnd.round_id} type="button" className={`sheet-item ${rnd.round_id === selected?.round_id ? 'selected' : ''}`} onClick={() => onSelect('rounds', rnd.round_id)}>
          <span className="sheet-item-head"><strong className="mono">{rnd.round_id} · {rnd.process_id} / Round {rnd.round}</strong></span>
          <span className="sheet-item-body">{[rnd.finality || rnd.finality_code, rnd.opened, rnd.how_opened].filter(Boolean).join(' · ')}</span>
        </button>)}
        {!rounds.length && <Empty>No numbered rounds derived for this deal.</Empty>}
      </div>
      <div className="sheet-editor" ref={editorRef}>
        {selected ? <>
          <div className="editor-head">
            <div>
              <h3><span className="mono">{selected.round_id}</span> · {selected.process_id} / Round {selected.round}</h3>
              <p><span className="mono">{selected.opened || '—'}</span>{selected.finality ? ` · ${selected.finality}` : ''}</p>
            </div>
            {openEvent && onJumpEvent && <Button appearance="secondary" onClick={() => onJumpEvent(openEvent.id)}>Opening event {openEvent.id}</Button>}
          </div>
          {(deal.derived?.deadlines || []).filter(d => d.round_id === selected.round_id && d.request_id).map(d => <div key={d.setting_event_id} className="process-card">
            <strong>{d.due_date || d.due_date_text} · {d.deadline_outcome_excel || text(d.due_date_status).replaceAll('_', ' ')}</strong>
            <p>{d.recipient_names}{d.extended_party_ids && ' · Extra time for ' + d.extended_party_ids}</p>
            {[['Notice', d.setting_event_id], ['Outcome', d.is_reached ? d.event_id : null], ['By deadline', d.response_ids], ['Accepted late', d.late_bid_ids], ['Timing uncertain', d.uncertain_timing_ids]].map(([key, ids]) => ids && <div key={key}>
              {key} {ids.split('; ').map(id => <Button key={id} appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(id)}>{id}</Button>)}
            </div>)}
          </div>)}
          <p className="section-note">Open the first event to review the round, its invitations and its exclusions.</p>
          <div className="derived-strip">
            <span className="derived-strip-tag mono">Derived</span>
            <dl className="derived-strip-grid">
              <div><dt>Live at open</dt><dd className="mono">{formatRange(selected.live_open_lo, selected.live_open_hi)}</dd></div>
              <div><dt>Admitted</dt><dd className="mono">{formatRange(selected.admitted_lo, selected.admitted_hi)}</dd></div>
              <div><dt>Bids received</dt><dd className="mono">{selected.bids_received || '—'}</dd></div>
              <div><dt>Deadline outcome</dt><dd className="mono">{selected.deadline_outcome || '—'}</dd></div>
            </dl>
          </div>
          <dl className="settings-status">
            {details.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="mono">{text(v)}</dd></div>)}
          </dl>
        </> : <Empty>Select a round to inspect derived metrics.</Empty>}
      </div>
    </SplitPane>
  </div>;
}

export function QuestionsTab({ deal, selectedId, onSelect, onAdd, onMove, onDelete, onEdit, editable, onJumpEvent, dirtyFor, trace }) {
  const questions = deal.doc?.questions || [];
  const eventsById = useMemo(() => new Map((deal.doc?.events || []).map(ev => [ev.id, ev])), [deal.doc?.events]);
  const selected = questions.find(q => q.id === selectedId) || questions[0] || null;
  const index = questions.findIndex(q => q.id === selected?.id);
  const editorRef = useRef(null), listRef = useRef(null);
  useEffect(() => { if (editorRef.current) editorRef.current.scrollTop = 0; }, [selected?.id]);
  useRevealSelected(listRef, '.sheet-item.selected', null, selected?.id);

  const dirty = selected ? dirtyFor('questions', selected.id) : new Set();
  const set = patch => onEdit('questions', selected.id, patch);

  return <div className="other-sheet">
    <div className="section-head">
      <h2>Questions</h2>
      <span className="head-count mono">{count(questions.length, 'question')}</span>
      {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={() => onAdd('questions')}>Add question</Button>}
    </div>
    <SplitPane className="sheet-body" name="Questions list and editor" storageKey="sheet.questions" mobileStack mobileDefaultSize={96} defaultSize={240} minStart={150} minEnd={360}>
      <div className="sheet-list" ref={listRef}>
        {questions.map(q => <button key={q.id} type="button" className={`sheet-item ${q.id === selected?.id ? 'selected' : ''}`} onClick={() => onSelect('questions', q.id)}>
          <span className="sheet-item-head"><strong className="mono">{q.id} · {q.kind || 'substantive'}</strong><RowMarks trace={trace} uid={q.id}/></span>
          <span className="sheet-item-body" title={text(q.question)}>{text(q.question)}</span>
        </button>)}
        {!questions.length && <Empty>No open questions recorded.</Empty>}
      </div>
      <div className="sheet-editor" ref={editorRef}>
        {selected ? <>
          <div className="editor-head"><h3><span className="mono">{selected.id}</span> · {selected.kind || 'question'}</h3></div>
          <RecordActions editable={editable} canUp={index > 0} canDown={index < questions.length - 1}
            onUp={() => onMove('questions', selected.id, -1)} onDown={() => onMove('questions', selected.id, 1)}
            onDelete={() => onDelete('questions', selected.id)}/>
          <div className="field-grid">
            <div className={`field-cell ${dirty.has('kind') ? 'is-dirty' : ''}`}>
              <Field label={fieldLabel('Kind', dirty.has('kind'))}>
                <Select value={text(selected.kind)} disabled={!editable} onChange={(_, d) => set({ kind: d.value })}>
                  {(deal.choices?.question_kind || ['substantive', 'process']).map(k => <option key={k} value={k}>{k}</option>)}
                </Select>
              </Field>
            </div>
            <div className="field-cell"><Field label="Pages (comma-separated)"><CsvInput value={selected.pages} disabled={!editable} mono onCommit={val => set({ pages: val })}/></Field></div>
            <div className="field-cell"><Field label="Event IDs (comma-separated)"><CsvInput value={selected.event_ids} disabled={!editable} mono placeholder="e1, e2" onCommit={val => set({ event_ids: val })}/></Field></div>
            <div className="field-cell"><Field label="Omitted source ref"><Input value={text(selected.omitted_source_ref)} disabled={!editable} onChange={(_, d) => set({ omitted_source_ref: d.value || null })}/></Field></div>
            <div className="field-cell span-all"><Field label="Question"><Textarea value={text(selected.question)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ question: d.value })}/></Field></div>
            <div className="field-cell span-all"><Field label="Recommended answer"><Textarea value={text(selected.recommended_answer)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ recommended_answer: d.value })}/></Field></div>
            <div className="field-cell span-all"><Field label="Rationale"><Textarea value={text(selected.rationale)} disabled={!editable} resize="none" className="resizable-textarea" rows={3} onChange={(_, d) => set({ rationale: d.value })}/></Field></div>
            <div className="field-cell span-all"><Field label="Impact"><Textarea value={text(selected.impact)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ impact: d.value })}/></Field></div>
          </div>
          {Array.isArray(selected.event_ids) && selected.event_ids.length > 0 && <div className="reference-links">
            <span className="reference-label">Referenced events</span>
            {selected.event_ids.map(eid => {
              const ev = eventsById.get(eid);
              return <Button key={eid} appearance="subtle" className="link-button" onClick={() => onJumpEvent(eid)}>
                <span className="mono">{eid}</span>{ev ? ` · ${deal.choices?.event_type_labels?.[ev.event_type] || ev.event_type}` : ''}
              </Button>;
            })}
          </div>}
          {trace && <Comments key={`questions:${selected.id}`} trace={trace} target={{ kind: 'row', sheet: 'questions', uid: selected.id }}/>}
        </> : <Empty>Select a question or add one.</Empty>}
      </div>
    </SplitPane>
  </div>;
}

export function DealTab({ deal, editable, onEditDeal, onEditProcess, onAddProcess, onDeleteProcess, dirtyDeal, dirtyFor, trace }) {
  const d = deal.doc?.deal || {};
  const derivedDeal = deal.derived?.deal || null;
  const processes = deal.doc?.processes || [];
  const advisers = Array.isArray(d.advisers) ? d.advisers : [];
  const adviserRoles = deal.choices?.adviser_role || ['financial', 'legal'];
  const derivedProcs = useMemo(() => new Map((deal.derived?.processes || []).map(p => [p.process_id, p])), [deal.derived?.processes]);
  const setD = patch => onEditDeal(patch);
  const authors = trace?.authors?.deal || {};
  const setAdvisers = next => setD({ advisers: next.length ? next : null });
  const updateAdviser = (idx, patch) => setAdvisers(advisers.map((adv, i) => {
    if (i !== idx) return adv;
    const merged = { ...adv, ...patch };
    for (const [k, v] of Object.entries(merged)) if (v === null) delete merged[k];
    return merged;
  }));
  const addAdviser = () => setAdvisers([...advisers, { name: '', role: adviserRoles[0] || 'financial' }]);
  const removeAdviser = idx => setAdvisers(advisers.filter((_, i) => i !== idx));

  return <div className="deal-tab paper-column">
    <div className="section-head">
      <h2>Deal &amp; processes</h2>
      <span className="head-count mono">{deal.schema_version || 'Schema unknown'}</span>
    </div>
    {derivedDeal && <div className="derived-strip">
      <span className="derived-strip-tag mono">Derived</span>
      <dl className="derived-strip-grid">
        <div><dt>Acquirer</dt><dd className="mono">{derivedDeal.acquirer ? `${derivedDeal.acquirer}${derivedDeal.acquirer_id ? ` (${derivedDeal.acquirer_id})` : ''}` : '—'}</dd></div>
        <div><dt>Signed</dt><dd className="mono">{derivedDeal.merger_signed || '—'}</dd></div>
        <div><dt>Announced</dt><dd className="mono">{derivedDeal.merger_announced || '—'}</dd></div>
        <div><dt>Initiation</dt><dd className="mono">{derivedDeal.initiation_excel || derivedDeal.initiation || '—'}</dd></div>
        <div><dt>Auction screen</dt><dd className="mono">{derivedDeal.auction_screen || '—'}</dd></div>
        <div><dt>Whole bids</dt><dd className="mono">{derivedDeal.whole_bid_count ?? 0} ({derivedDeal.formal_bid_count_t1 ?? 0} T1)</dd></div>
        <div><dt>Est. sample</dt><dd className="mono">{derivedDeal.estimation_sample ? 'Yes' : 'No'}</dd></div>
        {derivedDeal.target_financial_advisers && <div><dt>Fin. advisers</dt><dd>{derivedDeal.target_financial_advisers}</dd></div>}
        {derivedDeal.target_legal_advisers && <div><dt>Legal advisers</dt><dd>{derivedDeal.target_legal_advisers}</dd></div>}
      </dl>
    </div>}
    <div className="field-grid">
      <div className={`field-cell ${dirtyDeal.has('target_name') ? 'is-dirty' : ''}`}>
        <Field label={fieldLabel('Target name', dirtyDeal.has('target_name'))}><Input value={text(d.target_name)} disabled={!editable} onChange={(_, v) => setD({ target_name: v.value })}/></Field>
        <FieldAuthor author={authors.target_name} field="Target name" onOpenRevision={trace?.onOpenRevision}/>
      </div>
      <div className="field-cell">
        <Field label={fieldLabel('Target short name', dirtyDeal.has('target_short_name'))}><Input value={text(d.target_short_name)} disabled={!editable} placeholder="Target" onChange={(_, v) => setD({ target_short_name: v.value || null })}/></Field>
      </div>
      <div className="field-cell span-all">
        <Field label="Acquirer type note"><Input value={text(d.acquirer_type_note)} disabled={!editable} onChange={(_, v) => setD({ acquirer_type_note: v.value || null })}/></Field>
      </div>
      <div className="field-cell span-all">
        <Field label={fieldLabel('Agreed consideration', dirtyDeal.has('agreed_consideration'))}><Input value={text(d.agreed_consideration)} disabled={!editable} onChange={(_, v) => setD({ agreed_consideration: v.value })}/></Field>
      </div>
      <div className="field-cell"><Field label="Agreed upfront price"><NumberInput value={d.agreed_upfront_price} disabled={!editable} onCommit={val => setD({ agreed_upfront_price: val })}/></Field></div>
      <div className="field-cell"><Field label="Agreed stock %"><NumberInput value={d.agreed_stock_pct} disabled={!editable} onCommit={val => setD({ agreed_stock_pct: val })}/></Field></div>
      <div className="field-cell"><Field label="Agreed CVR max"><NumberInput value={d.agreed_cvr_max} disabled={!editable} onCommit={val => setD({ agreed_cvr_max: val })}/></Field></div>
      <div className="field-cell"><Field label="Filing type"><Input input={{ className: 'mono' }} value={text(d.filing_type)} disabled={!editable} onChange={(_, v) => setD({ filing_type: v.value })}/></Field></div>
      <div className="field-cell"><Field label="Filing date"><Input input={{ className: 'mono' }} value={text(d.filing_date)} disabled={!editable} placeholder="YYYY-MM-DD" onChange={(_, v) => setD({ filing_date: v.value })}/></Field></div>
      <div className="field-cell"><Field label="Background pages"><Input input={{ className: 'mono' }} value={text(d.background_pages)} disabled={!editable} onChange={(_, v) => setD({ background_pages: v.value })}/></Field></div>
      <div className="field-cell"><Field label="Currency (omit when USD)"><Input input={{ className: 'mono' }} value={text(d.currency)} disabled={!editable} placeholder="USD" onChange={(_, v) => setD({ currency: v.value || null })}/></Field></div>
      <div className="field-cell">
        <Field label="Price unit (omit when per_share)">
          <Select value={text(d.price_unit)} disabled={!editable} onChange={(_, v) => setD({ price_unit: v.value || null })}>
            <option value="">Default (per_share)</option>
            {(deal.choices?.price_unit || []).map(u => <option key={u} value={u}>{u}</option>)}
          </Select>
        </Field>
      </div>
      <div className="field-cell span-all"><Field label="Price unit note"><Input value={text(d.price_unit_note)} disabled={!editable} onChange={(_, v) => setD({ price_unit_note: v.value || null })}/></Field></div>
      <div className="field-cell span-all"><Field label="Earlier approaches"><Textarea value={text(d.earlier_approaches)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, v) => setD({ earlier_approaches: v.value || null })}/></Field></div>
      <div className="field-cell span-all"><Field label="Non-whole scope note"><Input value={text(d.non_whole_scope_note)} disabled={!editable} onChange={(_, v) => setD({ non_whole_scope_note: v.value || null })}/></Field></div>
      <div className="field-cell span-all"><Field label="Account (4–6 sentence summary)"><Textarea value={text(d.account)} disabled={!editable} resize="none" className="resizable-textarea" rows={4} onChange={(_, v) => setD({ account: v.value })}/></Field></div>
    </div>

    <div className="section-head processes-head">
      <h3>Target advisers{dirtyDeal.has('advisers') && <span className="edited-mark" aria-hidden="true"> · edited</span>}</h3>
      <span className="head-count mono">{count(advisers.length, 'adviser')}</span>
      {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={addAdviser}>Add adviser</Button>}
    </div>
    {!advisers.length && <p className="section-note">No target financial or legal advisers recorded.</p>}
    {advisers.map((adv, idx) => <article key={idx} className="process-card">
      <div className="process-card-head">
        <strong>{adv.name || `Adviser ${idx + 1}`}</strong>
        <span className="mono tone-muted">{adv.role || 'financial'}</span>
        {editable && <Button appearance="subtle" className="danger" icon={<TrashIcon size={14}/>} onClick={() => removeAdviser(idx)}>Remove</Button>}
      </div>
      <div className="field-grid compact-grid">
        <div className="field-cell"><Field label="Name"><Input value={text(adv.name)} disabled={!editable} placeholder="e.g. Goldman Sachs" onChange={(_, v) => updateAdviser(idx, { name: v.value })}/></Field></div>
        <div className="field-cell"><Field label="Role">
          <Select value={text(adv.role || adviserRoles[0])} disabled={!editable} onChange={(_, v) => updateAdviser(idx, { role: v.value })}>
            {adviserRoles.map(r => <option key={r} value={r}>{r}</option>)}
          </Select>
        </Field></div>
        <div className="field-cell"><Field label="Engaged date (optional)"><Input input={{ className: 'mono' }} value={text(adv.engaged_date)} disabled={!editable} placeholder="YYYY-MM-DD or approx" onChange={(_, v) => updateAdviser(idx, { engaged_date: v.value || null })}/></Field></div>
        <div className="field-cell"><Field label="Note (optional)"><Input value={text(adv.note)} disabled={!editable} placeholder="e.g. Special Committee adviser" onChange={(_, v) => updateAdviser(idx, { note: v.value || null })}/></Field></div>
      </div>
    </article>)}

    <div className="section-head processes-head">
      <h3>Sale processes</h3>
      <span className="head-count mono">{count(processes.length, 'process')}</span>
      {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={onAddProcess}>Add process</Button>}
    </div>
    {processes.map(proc => {
      const dp = derivedProcs.get(proc.id);
      const pDirty = dirtyFor('processes', proc.id);
      const setP = patch => onEditProcess('processes', proc.id, patch);
      return <article key={proc.id} className="process-card">
        <div className="process-card-head">
          <strong className="mono">{proc.id} · Process {proc.process_num}</strong>
          {dp && <span className="mono tone-muted">{[dp.process_outcome, dp.acquirer, dp.merger_signed, dp.initiation_excel || dp.initiation, dp.auction_screen, dp.estimation_sample ? 'Included' : 'Excluded'].filter(Boolean).join(' · ')}</span>}
          {editable && processes.length > 1 && <Button appearance="subtle" className="danger" icon={<TrashIcon size={14}/>} onClick={() => onDeleteProcess('processes', proc.id)}>Delete</Button>}
        </div>
        <div className="field-grid compact-grid">
          <div className={`field-cell ${pDirty.has('process_num') ? 'is-dirty' : ''}`}>
            <Field label="process_num"><NumberInput integer value={proc.process_num} disabled={!editable} onCommit={val => setP({ process_num: val, ...hiddenFieldClears(proc, processFieldGroups(val)) })}/></Field>
          </div>
          {shownFields(processFieldGroups(proc.process_num)).has('restart_basis') && <>
            <div className="field-cell">
              <Field label="restart_basis">
                <Select value={text(proc.restart_basis)} disabled={!editable} onChange={(_, v) => setP({ restart_basis: v.value || null })}>
                  <option value="">Select…</option>
                  {(deal.choices?.restart_basis || []).map(opt => <option key={opt} value={opt}>{opt}</option>)}
                </Select>
              </Field>
            </div>
            <div className="field-cell">
              <Field label="last_acquirer_contact_date"><Input input={{ className: 'mono' }} value={text(proc.last_acquirer_contact_date)} disabled={!editable} placeholder="YYYY-MM-DD" onChange={(_, v) => setP({ last_acquirer_contact_date: v.value || null })}/></Field>
            </div>
          </>}
          <div className="field-cell span-all">
            <Field label="initiation_note"><Input value={text(proc.initiation_note)} disabled={!editable} onChange={(_, v) => setP({ initiation_note: v.value || null })}/></Field>
          </div>
        </div>
        {trace && <Comments key={`processes:${proc.id}`} trace={trace} target={{ kind: 'row', sheet: 'processes', uid: proc.id }} heading={`Comments (${proc.id})`}/>}
      </article>;
    })}
  </div>;
}
