import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Checkbox, Field, Input, Select, Textarea } from '@fluentui/react-components';
import {
  ArrowDownIcon, ArrowsSplitIcon, ArrowUpIcon, ChatCircleIcon, InfoIcon,
  PlusIcon, QuotesIcon, TrashIcon, WarningIcon,
} from '@phosphor-icons/react';
import SplitPane from './SplitPane';
import Comments from './Comments';
import { count, text } from './api';
import { changedByOther, displayName, initials, shortTime } from './trace';
import { plain, plainFlagTitle } from './labels.js';
import { compact, Dot, Empty, Message, SeverityGlyph } from './ui';

const SEVERITY_RANK = { error: 0, warning: 1, high: 1, medium: 2, low: 3, info: 3 };
const ISSUE_CAP = 6;
const EVENT_FIELDS = new Map(Object.entries(__COCKPIT__.eventFields));
const PAYLOAD = [...new Set(['inferred', ...Object.values(__COCKPIT__.eventFields).flat()])];
const WHOLE_BID_TYPES = new Set(__COCKPIT__.wholeBidTypes);
const BID_TYPES = new Set(__COCKPIT__.bidTypes);

function formatRange(lo, hi) {
  if (lo == null && hi == null) return '—';
  if (lo != null && hi != null) return lo === hi ? String(lo) : `${lo}–${hi}`;
  return lo != null ? `≥${lo}` : `≤${hi}`;
}

function parseNumber(raw, integer = false) {
  const s = text(raw).trim();
  if (!s) return null;
  const n = Number(s);
  return Number.isFinite(n) ? (integer ? Math.trunc(n) : n) : raw;
}

function CsvInput({ value, disabled, placeholder, mono = false, onCommit }) {
  const joined = Array.isArray(value) ? value.join(', ') : '';
  const [draft, setDraft] = useState(joined);
  const focused = useRef(false);
  useEffect(() => { if (!focused.current) setDraft(joined); }, [joined]);
  function commit(raw, norm = false) {
    const items = raw.split(',').map(s => s.trim()).filter(Boolean);
    const next = items.length ? items : null;
    if (norm) setDraft(items.join(', '));
    const cur = Array.isArray(value) && value.length ? value : null;
    const same = cur === next || (cur && next && cur.length === next.length && cur.every((v, i) => v === next[i]));
    if (!same) onCommit(next);
  }
  return (
    <Input
      value={draft}
      disabled={disabled}
      placeholder={placeholder}
      input={mono ? { className: 'mono' } : undefined}
      onFocus={() => { focused.current = true; }}
      onChange={(_, d) => { setDraft(d.value); commit(d.value); }}
      onBlur={() => { focused.current = false; commit(draft, true); }}
      onKeyDown={e => e.key === 'Enter' && commit(draft, true)}
    />
  );
}

function NumberInput({ value, integer = false, disabled, onCommit }) {
  const shown = text(value);
  const [draft, setDraft] = useState(shown);
  const focused = useRef(false);
  useEffect(() => { if (!focused.current) setDraft(shown); }, [shown]);
  function commit(raw = draft, norm = true) {
    const parsed = parseNumber(raw, integer);
    if (norm) setDraft(text(parsed));
    if (parsed !== (value ?? null)) onCommit(parsed);
  }
  return (
    <Input
      value={draft}
      disabled={disabled}
      inputMode={integer ? undefined : 'decimal'}
      input={{ className: 'mono' }}
      onFocus={() => { focused.current = true; }}
      onChange={(_, d) => {
        setDraft(d.value);
        const t = d.value.trim();
        if (!t || Number.isFinite(Number(t))) commit(d.value, false);
      }}
      onBlur={() => { focused.current = false; commit(draft, true); }}
      onKeyDown={e => e.key === 'Enter' && commit(draft, true)}
    />
  );
}

const shownFields = groups => new Set(groups.filter(([on]) => on).flatMap(([, f]) => f));
const clearHidden = (rec, fields, shown) => Object.fromEntries(fields.filter(f => !shown.has(f) && rec[f] != null).map(f => [f, null]));
const hiddenClears = (rec, groups) => clearHidden(rec, groups.flatMap(([, f]) => f), shownFields(groups));
const partyGroups = (role, bt) => [
  [role === 'bidder' || role === 'cohort', ['bidder_type', 'scope_only_partial']],
  [role === 'cohort' && bt === 'unknown', ['type_bound_note']],
];
const processGroups = n => [[n >= 2, ['restart_basis', 'last_acquirer_contact_date']]];
const countGroups = kind => [[kind === 'range', ['lo', 'hi']], [__COCKPIT__.numberCounts.includes(kind), ['n']]];

function eventFields(et, role, choices) {
  const f = new Set(EVENT_FIELDS.get(et));
  if (choices.inferred_event_types.includes(et)) f.add('inferred');
  if (!Object.values(choices.basis_event_type).includes(et)) f.delete('inferred_basis');
  if (role !== 'cohort') {
    f.delete('count');
    f.delete('mixed_cohort_formality');
  }
  if (role !== 'bidder') {
    f.delete('outside_cohorts');
    if (role !== 'cohort' || !__COCKPIT__.cohortSources.includes(et)) f.delete('from_cohorts');
  }
  return f;
}

function useRevealSelected(listRef, selector, horizontalChild, selectedKey) {
  useEffect(() => {
    const c = listRef.current;
    if (!c) return;
    const reveal = () => {
      const target = c.querySelector(selector);
      if (!target) return;
      if (c.parentElement?.classList.contains('split-horizontal')) {
        const s = horizontalChild ? c.querySelector(horizontalChild) : c;
        if (!s) return;
        const a = target.getBoundingClientRect();
        const v = s.getBoundingClientRect();
        if (a.left < v.left + 12) s.scrollLeft += a.left - v.left - 12;
        else if (a.right > v.right - 12) s.scrollLeft += a.right - v.right + 12;
      } else {
        const a = target.getBoundingClientRect();
        const v = c.getBoundingClientRect();
        const head = c.querySelector('.section-head')?.getBoundingClientRect().height || 0;
        if (a.top < v.top + head + 12 || a.bottom > v.bottom - 12) {
          c.scrollTop += a.top - v.top - head - Math.min(90, c.clientHeight * 0.22);
        }
      }
    };
    const frame = requestAnimationFrame(reveal);
    const obs = new ResizeObserver(reveal);
    obs.observe(c);
    return () => {
      cancelAnimationFrame(frame);
      obs.disconnect();
    };
  }, [selectedKey]);
}

const fieldLabel = (label, dirty = false) => (dirty ? { children: <>{label}<span className="edited-mark" aria-hidden="true"> · edited</span></> } : label);

function FieldAuthor({ author, field, onOpenRevision }) {
  if (!author?.actor) return null;
  const label = [displayName(author.actor), author.at && shortTime(author.at), author.revision != null && `revision ${author.revision}`].filter(Boolean).join(' · ');
  return <span className="field-author"><Button appearance="subtle" className="link-button" aria-label={`${field} last changed by ${label}; open history`} onClick={() => onOpenRevision?.(author.revision)}>{label}</Button></span>;
}

function Cell({ label, dirty, author, onOpenRevision, spanAll, evidence, hint, children }) {
  const isDirty = Boolean(dirty);
  const cls = ['field-cell', spanAll && 'span-all', evidence && 'evidence-field', isDirty && 'is-dirty']
    .filter(Boolean)
    .join(' ');
  return (
    <div className={cls}>
      <Field label={fieldLabel(label, isDirty)} hint={hint}>{children}</Field>
      {author && <FieldAuthor author={author} field={label} onOpenRevision={onOpenRevision}/>}
    </div>
  );
}

function SelectBox({ value, disabled, blank, options, labels, onChange }) {
  return <Select value={text(value)} disabled={disabled} onChange={(_, d) => onChange(d.value)}>
    {blank !== undefined && <option value="">{blank}</option>}
    {(options || []).map(opt => {
      const [v, l] = Array.isArray(opt) ? opt : [opt, labels?.[opt] || plain(opt)];
      return <option key={v} value={v}>{l}</option>;
    })}
  </Select>;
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
  return <div className="issues">
    <ul>{(expanded ? list : list.slice(0, ISSUE_CAP)).map((x, i) => <li key={i} className={`issue ${x.severity || 'info'}`}>
      <SeverityGlyph severity={x.severity === 'high' ? 'warning' : x.severity} size={16}/>
      <code className="issue-code" title={x.code}>{plainFlagTitle(x.code || x.severity || 'info')}</code>
      <span className="issue-message">{x.path && <span className="issue-column">{x.path} · </span>}{x.message}</span>
    </li>)}</ul>
    {list.length > ISSUE_CAP && <Button appearance="subtle" className="text-button" onClick={() => setExpanded(v => !v)}>{expanded ? 'Show fewer' : `Show ${list.length - ISSUE_CAP} more`}</Button>}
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

function DerivedBar({ items, label }) {
  const list = items.filter(Boolean);
  if (!list.length) return null;
  return <div className="derived-strip" aria-label={label}>
    <span className="derived-strip-tag mono">Calculated</span>
    <dl className="derived-strip-grid">{list.map(([k, v, raw]) => <div key={k}><dt>{k}</dt><dd className={raw ? undefined : 'mono'}>{v}</dd></div>)}</dl>
  </div>;
}

function DerivedStrip({ derivedEvent: de, derivedBid: db, readings, onJumpEvent }) {
  if (!de && !db) return null;
  const bid = db || (de?.formality ? de : null);
  const cells = [];
  if (bid) {
    const cues = [bid.basis_documents && 'Documents', bid.basis_final_round && 'Final round', bid.basis_definitive_neg && 'Definitive negotiation'].filter(Boolean);
    const other = (readings || []).filter(r => bid[r] && !['T0', 'T1', 'T1_T2', 'T1_alone'].includes(r) && bid[r] !== bid.T1);
    cells.push(['Formality', ['T0', 'T1', 'T1_T2'].filter(r => bid[r]).map(r => `${r} ${bid[r]}`).join(' · ')]);
    if (cues.length) cells.push(['Basis for T0', cues.join(' · ')]);
    if (other.length) cells.push(['Other results', other.map(r => `${r} ${bid[r]}`).join(' · ')]);
    cells.push(['Conditions', [bid.conditions, bid.conditions_basis].filter(Boolean).join(' · ')]);
    if (bid.heavy_triggers) cells.push(['Reason for downgrade', bid.heavy_triggers.split('; ').map(plain).join(' · ')]);
    if (bid.formal_upgrade_readings) cells.push(['Formal upgrade', bid.formal_upgrade_readings]);
    if (bid.same_offer_as || bid.price_low != null || bid.price_high != null) {
      const mix = bid.stock_pct === 0 ? 'Cash' : typeof bid.stock_pct === 'number' ? `${bid.stock_pct}% stock` : bid.stock_pct;
      cells.push([bid.same_offer_as ? 'Standing offer' : 'Upfront', <>
        {[formatRange(bid.price_low, bid.price_high), mix].filter(Boolean).join(' · ')}
        {bid.same_offer_as && <> · <Button appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(bid.same_offer_as)}>From {bid.same_offer_as}</Button></>}
      </>]);
    }
    if (bid.cvr_terms) cells.push(['Contingent payment', [bid.cvr_value, bid.cvr_terms].filter(v => v != null).join(' · ')]);
    if (bid.price_obs_terms__T1 != null) {
      cells.push(['Price observation', `T1 ${bid.price_obs_terms__T1 ? 'Yes' : 'No'} · T1_T2 ${bid.price_obs_terms__T1_T2 ? 'Yes' : 'No'}`]);
      cells.push(['This offer alone', [`Diligence ${bid.due_diligence_alone}`, `Financing ${bid.financing_alone}`, `Conditions ${bid.conditions_alone}`, `T1 ${bid.T1_alone}`, bid.price_obs_terms__T1_alone ? 'Price included' : 'Price excluded'].join(' · ')]);
    }
    if (bid.response_timing) cells.push(['Bid timing', bid.response_timing]);
    if (bid.participation_status) cells.push(['Participation', bid.participation_status]);
  }
  if (de?.request_id && de.request_id !== de.event_id) cells.push(['Request', <Button appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(de.request_id)}>{de.request_id}</Button>]);
  if (de && (de.live_lo != null || de.live_hi != null)) {
    const live = formatRange(de.live_lo, de.live_hi);
    cells.push(['Live bidders', `${live}${de.live_point != null && String(de.live_point) !== live ? ` (point estimate ${de.live_point})` : ''}`]);
  }
  if (de?.exit_actor || de?.exit__inferred_as_dropout) {
    cells.push(['Exit coding', [de.exit_actor && `Exit by ${de.exit_actor}`, de.exit_source && plain(de.exit_source), de.exit__inferred_as_dropout && `As dropout: ${plain(de.exit__inferred_as_dropout)}`, de.exit__inferred_as_censoring && `As censoring: ${plain(de.exit__inferred_as_censoring)}`].filter(Boolean).join(' · ')]);
  }
  return <DerivedBar items={cells} label="Calculated values"/>;
}

function buildInterleavedEvents(docEvents, derivedEvents) {
  const realIds = new Set((docEvents || []).map(ev => ev.id));
  const after = new Map();
  const leading = [];
  let lastReal = null;
  for (const dev of derivedEvents || []) {
    if (!dev.is_synthetic && realIds.has(dev.event_id)) {
      lastReal = dev.event_id;
    } else if (dev.is_synthetic) {
      if (lastReal == null) {
        leading.push(dev);
      } else {
        if (!after.has(lastReal)) after.set(lastReal, []);
        after.get(lastReal).push(dev);
      }
    }
  }
  return [
    ...leading.map(d => ({ kind: 'synthetic', id: d.event_id, derived: d })),
    ...(docEvents || []).flatMap(ev => [
      { kind: 'real', id: ev.id, ev },
      ...(after.get(ev.id) || []).map(d => ({ kind: 'synthetic', id: d.event_id, derived: d })),
    ]),
  ];
}

function EventSummary({
  item, selected, partyMap, labels, derivedEvent: de, derivedBid: db,
  quote, review, hasError, trace, onClick,
}) {
  if (item.kind === 'synthetic') {
    const d = item.derived;
    const live = d.live_lo != null || d.live_hi != null ? formatRange(d.live_lo, d.live_hi) : '';
    return <button type="button" className={`event-item synthetic ${selected ? 'selected' : ''}`} onClick={onClick}>
      <span className="event-line"><span className="synthetic-badge mono">inferred exit</span><span className="event-date mono">{d.when || d.sort_date || '—'}</span>{live && <span className="live-chip mono" title="Live bidders after this event">{live} live</span>}</span>
      <span className="event-text" title={[d.event, d.who, plain(d.inferred_basis)].filter(Boolean).join(' · ')}><strong>{d.event || d.event_type}</strong><span className="event-detail">{[d.who, plain(d.inferred_basis)].filter(Boolean).join(' · ')}</span></span>
    </button>;
  }
  const ev = item.ev;
  const when = ev.date || ev.when || 'Date unstated';
  const party = ev.party_id === 'target' ? 'Target' : (partyMap.get(ev.party_id)?.name || ev.party_id || '');
  const evLabel = labels?.[ev.event_type] || ev.event_type || 'Untitled event';
  const detail = [party, ev.process_id, ev.round_id || ev.stage].filter(Boolean).join(' · ');
  const reviewLabel = review?.status === 'reviewed' ? 'Reviewed' : review?.status === 'needs_decision' ? 'Needs decision' : '';
  const live = de && (de.live_lo != null || de.live_hi != null) ? formatRange(de.live_lo, de.live_hi) : '';
  const t1 = db?.T1;
  const cond = db?.conditions;
  return <button type="button" id={`row-${ev.id}`} className={`event-item ${selected ? 'selected' : ''}`} onClick={onClick}>
    <span className="event-line">
      {text(ev.id).startsWith('new-') ? <span className="event-number mono tone-warning"><Dot tone="warning"/> New</span> : <span className="event-number mono">{ev.id}</span>}
      <span className="event-date mono" title={when}>{when}</span>
      {hasError && <Dot tone="error" title="Validation error"/>}
      <RowMarks trace={trace} uid={ev.id}/>
      {quote && (quote.located ? <span className="quote-location mono">{quote.found_page ? `p. ${quote.found_page}` : 'located'}</span> : <span className="quote-location missing"><WarningIcon size={12} className="tone-warning" aria-hidden="true"/> {text(ev.quote).trim() ? 'quote not found' : 'no quote'}</span>)}
      {reviewLabel && <span className="event-review"><Dot tone={review.status === 'reviewed' ? 'success' : 'warning'} title={reviewLabel}/><span className="sr-only">{reviewLabel}</span></span>}
    </span>
    <span className="event-text" title={[evLabel, detail].filter(Boolean).join(' · ')}><strong>{evLabel}</strong>{detail && <span className="event-detail">{detail}</span>}</span>
    {(live || t1 || cond) && <span className="event-badges mono">
      {live && <span className="live-chip">{live} live</span>}{t1 && <span className="meta-chip">T1:{t1}</span>}
      {cond && <span className={`meta-chip ${cond === 'Heavy' ? 'tone-warning' : ''}`}>{cond}</span>}
    </span>}
  </button>;
}

function EventEditorForm({ deal, ev, choices, editable, dirtyFields, authors, onEdit, onOpenRevision }) {
  const parties = deal.doc?.parties || [];
  const processes = deal.doc?.processes || [];
  const events = deal.doc?.events || [];
  const roundOptions = useMemo(() => {
    const seen = new Set();
    const list = [];
    for (const i of events) {
      if (i.event_type === 'round_opened' && i.round_id && !seen.has(i.round_id)) {
        seen.add(i.round_id);
        list.push({ id: i.round_id, process_id: i.process_id || '?', round_num: i.round_num });
      }
    }
    if (ev.round_id && !seen.has(ev.round_id)) list.push({ id: ev.round_id, process_id: ev.process_id || '?', round_num: null });
    return list;
  }, [events, ev.round_id, ev.process_id]);
  const nextRoundId = useMemo(
    () => `r${events.reduce((top, i) => Math.max(top, Number(/^r(\d+)$/.exec(text(i.round_id))?.[1] || 0)), 0) + 1}`,
    [events],
  );
  const nextRoundNum = pid => events
    .filter(i => i.event_type === 'round_opened' && i.process_id === pid && Number.isInteger(i.round_num))
    .reduce((m, i) => Math.max(m, i.round_num), 0) + 1;
  const roleOf = pid => (pid === 'target' ? 'target' : parties.find(p => p.id === pid)?.role || '');
  const cohorts = parties.filter(p => p.role === 'cohort');
  const et = ev.event_type || '';
  const earlier = events.slice(0, events.findIndex(o => o.id === ev.id)).filter(o => o.process_id === ev.process_id);
  const requests = earlier.filter(
    o => o.event_type === 'deadline_set' && (et === 'bid' || (o.round_id === ev.round_id && o.stage === ev.stage)),
  );
  const roundRefEvents = useMemo(() => {
    if (et !== 'round_opened' || !ev.round_id) return [];
    if (events.some(i => i.id !== ev.id && i.event_type === 'round_opened' && i.round_id === ev.round_id)) return [];
    return events.filter(i => i.id !== ev.id && i.round_id === ev.round_id).map(i => i.id);
  }, [et, ev.id, ev.round_id, events]);
  const roundIdLocked = roundRefEvents.length > 0;

  const set = patch => onEdit('events', ev.id, patch);
  const setSub = (key, patch) => set({ [key]: { ...(ev[key] || {}), ...patch } });
  const setClearing = patch => {
    if (patch.event_type === 'round_opened') {
      patch = {
        ...patch,
        ...(!ev.round_id && { round_id: nextRoundId, stage: null }),
        ...(ev.round_num == null && { round_num: nextRoundNum(ev.process_id) }),
        ...(!ev.opening_trigger && { opening_trigger: 'competitive_outreach' }),
        ...(!ev.finality && { finality: 'not_final' }),
      };
    }
    const next = { ...ev, ...patch };
    const role = roleOf(next.party_id);
    const clears = clearHidden(next, PAYLOAD, eventFields(next.event_type, role, choices));
    if (role !== 'cohort') {
      for (const [k, flag] of [['cvr', 'cohort_partial'], ['conditions', 'cohort_conditions_vary']]) {
        if (next[k]?.[flag] == null || k in clears) continue;
        const rest = { ...next[k] };
        delete rest[flag];
        clears[k] = k === 'cvr' && !Object.keys(rest).length ? null : rest;
      }
    }
    set({ ...patch, ...clears });
  };

  const partyRole = roleOf(ev.party_id);
  const isCohort = partyRole === 'cohort';
  const shown = eventFields(et, partyRole, choices);
  const show = f => shown.has(f);
  const signingTerms = et === 'merger_agreement_signed' && !ev.partial_signing;
  const amendment = ev.unpriced_basis === 'condition_only';
  const countObj = ev.count || {};
  const countShown = shownFields(countGroups(countObj.kind));
  const upfrontObj = ev.upfront || {};
  const otherObj = ev.other_scope || {};
  const stockObj = ev.stock || {};
  const cvrObj = ev.cvr || {};
  const condObj = ev.conditions || {};
  const gcObj = ev.group_change || {};

  const cell = (field, label, control, opts = {}) => (
    <Cell
      key={field}
      label={label}
      dirty={dirtyFields?.has(field)}
      author={authors?.[field]}
      onOpenRevision={onOpenRevision}
      {...opts}
    >
      {control}
    </Cell>
  );
  const subCell = (label, control, spanAll) => (
    <Cell key={label} label={label} spanAll={spanAll}>{control}</Cell>
  );
  const chk = (label, val, onChange) => (
    <Checkbox
      key={label}
      label={label}
      checked={Boolean(val)}
      disabled={!editable}
      onChange={(_, d) => onChange(Boolean(d.checked))}
    />
  );
  const txt = (f, l, { mono, placeholder, onChange, ...opts } = {}) => cell(
    f,
    l,
    <Input
      value={text(ev[f])}
      disabled={!editable}
      input={mono ? { className: 'mono' } : undefined}
      placeholder={placeholder}
      onChange={(_, d) => (onChange ? onChange(d.value) : set({ [f]: d.value || null }))}
    />,
    opts,
  );
  const sel = (f, l, { options, labels, blank = 'Select…', onChange, ...opts } = {}) => cell(
    f,
    l,
    <SelectBox
      value={ev[f]}
      disabled={!editable}
      blank={blank}
      options={options}
      labels={labels}
      onChange={onChange || (v => set({ [f]: v || null }))}
    />,
    opts,
  );
  const csv = (f, l, { placeholder, onCommit, disabled, ...opts } = {}) => cell(
    f,
    l,
    <CsvInput
      value={ev[f]}
      disabled={!editable || disabled}
      mono
      placeholder={placeholder}
      onCommit={onCommit || (v => set({ [f]: v }))}
    />,
    opts,
  );
  const num = (f, l, { integer = true, ...opts } = {}) => cell(
    f,
    l,
    <NumberInput integer={integer} value={ev[f]} disabled={!editable} onCommit={v => set({ [f]: v })}/>,
    opts,
  );
  const sNum = (obj, key, f, l, integer = false) => subCell(
    l,
    <NumberInput integer={integer} value={obj[f]} disabled={!editable} onCommit={v => setSub(key, { [f]: v })}/>,
  );
  const sTxt = (obj, key, f, l) => subCell(
    l,
    <Input value={text(obj[f])} disabled={!editable} onChange={(_, d) => setSub(key, { [f]: d.value || null })}/>,
  );

  return <div className="field-grid">
    {cell('quote', 'Quote', <Textarea value={text(ev.quote)} disabled={!editable} resize="none" className="resizable-textarea serif-textarea" rows={3} onChange={(_, d) => set({ quote: d.value })}/>, { spanAll: true, evidence: true, hint: 'Copy 1–30 consecutive words exactly from the filing. Select text in the filing pane to fill quote and page.' })}
    {txt('page', 'Page', { mono: true, placeholder: 'e.g. 31', onChange: v => set({ page: v }) })}
    {csv('also_pages', 'Also pages', { placeholder: 'e.g. 32, 35' })}

    {sel('event_type', 'Event type', { blank: 'Select event type…', options: choices?.event_type, labels: choices?.event_type_labels, onChange: v => setClearing({ event_type: v }) })}
    {sel('party_id', 'Party', { blank: 'Select party…', options: [['target', 'Target'], ...parties.map(p => [p.id, `${p.id} — ${p.name} (${p.role})`])], onChange: v => setClearing({ party_id: v }) })}
    {sel('process_id', 'Process', { blank: 'Select process…', options: processes.map(p => [p.id, `${p.id} (Process ${p.process_num})`]), onChange: v => set({ process_id: v }) })}

    {et === 'round_opened'
      ? cell('round_id', 'Round ID (r1, r2, …)', <Input value={text(ev.round_id)} disabled={!editable || roundIdLocked} input={{ className: 'mono' }} placeholder={nextRoundId} onChange={(_, d) => set(d.value ? { round_id: d.value.trim(), stage: null } : { round_id: null })}/>,
          { hint: roundIdLocked ? `Locked: still referenced by ${roundRefEvents.slice(0, 4).join(', ')}${roundRefEvents.length > 4 ? ` (+${roundRefEvents.length - 4} more)` : ''}. Move or remove those references first.` : 'This event opens the round and sets its ID.' })
      : sel('round_id', 'Round (or Stage below)', { blank: 'None (use stage)', options: roundOptions.map(r => [r.id, `${r.id} (${r.process_id} / Round ${r.round_num ?? '?'})`]), onChange: v => set(v ? { round_id: v, stage: null } : { round_id: null }) })}
    {cell('stage', 'Stage (use a round or a stage, not both)', <SelectBox value={ev.stage} disabled={!editable || roundIdLocked} blank="None (use round)" options={choices?.stage || ['pre', 'post']} onChange={v => set(v ? { stage: v, round_id: null } : { stage: null })}/>)}

    {txt('date', 'Exact date (YYYY-MM-DD)', { mono: true, placeholder: 'YYYY-MM-DD', hint: 'For an exact day. Leave the imprecise timing and the date range empty.', onChange: v => set(v ? { date: v, when: null, date_from: null, date_to: null } : { date: null }) })}
    {txt('when', 'Imprecise timing', { placeholder: 'e.g. Early May 2021', onChange: v => set(v ? { when: v, date: null } : { when: null }) })}
    {txt('date_from', 'Date from', { mono: true, placeholder: 'YYYY-MM-DD' })}
    {txt('date_to', 'Date to', { mono: true, placeholder: 'YYYY-MM-DD' })}

    {['inferred', 'reused_nda', 'scope_pivot_partial', 'partial_signing'].some(show) && <div className="field-cell span-all checkbox-row">
      {show('inferred') && chk(plain('inferred'), ev.inferred, c => set({ inferred: c, ...(c ? {} : { inferred_basis: null }) }))}
      {show('reused_nda') && chk(plain('reused_nda'), ev.reused_nda, c => set({ reused_nda: c }))}
      {show('scope_pivot_partial') && chk(plain('scope_pivot_partial'), ev.scope_pivot_partial, c => set({ scope_pivot_partial: c }))}
      {show('partial_signing') && chk(plain('partial_signing'), ev.partial_signing, c => set({ partial_signing: c, ...(c ? { upfront: null, stock: null, cvr: null } : {}) }))}
    </div>}

    {cell('note', 'Note', <Textarea value={text(ev.note)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ note: d.value || null })}/>, { spanAll: true })}

    {(show('count') || Boolean(ev.count)) && <fieldset className="payload-group span-all"><legend>Cohort count</legend><div className="field-grid compact-grid">
      {cell('count', 'Count kind', <SelectBox value={countObj.kind} disabled={!editable} blank="None" options={choices?.count_kind} onChange={v => set({ count: v ? { ...countObj, kind: v, ...hiddenClears(countObj, countGroups(v)) } : null })}/>)}
      {countShown.has('lo') && <>{sNum(countObj, 'count', 'lo', 'Lowest', true)}{sNum(countObj, 'count', 'hi', 'Highest', true)}</>}
      {countShown.has('n') && sNum(countObj, 'count', 'n', 'Number', true)}
      {sTxt(countObj, 'count', 'raw_phrase', plain('raw_phrase'))}
      <Cell label={plain('named_ids')} spanAll hint="Bidders recorded separately that this count also includes."><CsvInput value={countObj.named_ids} disabled={!editable} mono placeholder="b1, b2" onCommit={v => setSub('count', { named_ids: v })}/></Cell>
    </div></fieldset>}

    {(show('from_cohorts') || show('outside_cohorts')) && <fieldset className="payload-group span-all"><legend>Cohort linking</legend><div className="field-grid compact-grid">
      {show('from_cohorts') && csv('from_cohorts', plain('from_cohorts'), { placeholder: 'c1, c2', onCommit: v => set({ from_cohorts: v, ...(v ? { outside_cohorts: null } : {}) }), hint: cohorts.length ? `Available cohorts: ${cohorts.map(c => `${c.id} (${c.name})`).join(', ')}` : 'Cohort IDs start with c.' })}
      {show('outside_cohorts') && <div className="field-cell checkbox-row">{chk(plain('outside_cohorts'), ev.outside_cohorts, c => set({ outside_cohorts: c, ...(c ? { from_cohorts: null } : {}) }))}</div>}
    </div></fieldset>}

    {show('round_num') && <fieldset className="payload-group span-all"><legend>Round opening</legend><div className="field-grid compact-grid">
      {num('round_num', plain('round_num'))}
      {sel('opening_trigger', plain('opening_trigger'), { options: choices?.opening_trigger })}
      {sel('finality', plain('finality'), { options: (choices?.finality || []).map(o => [o, choices?.finality_labels?.[o] || o]) })}
      {csv('invited_ids', plain('invited_ids'), { placeholder: 'b1, b2, c1' })}
      {csv('excluded_ids', plain('excluded_ids'), { placeholder: 'b3' })}
    </div></fieldset>}

    {show('request_id') && (requests.length > 0 || ev.request_id) && sel('request_id', 'Original bid request', {
      blank: et === 'stage_admission' || ev.uninvited ? 'No request link' : 'Use the unique match',
      options: [...(ev.request_id && !requests.some(r => r.id === ev.request_id) ? [[ev.request_id, `${ev.request_id} · check link`]] : []),
        ...requests.map(r => [r.id, `${r.id} · ${r.due_date || r.due_date_text} · ${r.recipient_party_ids?.length === 0 ? 'recipients unknown' : r.recipient_party_ids?.join(', ') || 'all eligible'}`])],
    })}

    {show('due_date') && <fieldset className="payload-group span-all"><legend>Deadline details</legend><div className="field-grid compact-grid">
      {txt('due_date', plain('due_date'), { mono: true, placeholder: 'YYYY-MM-DD' })}
      {txt('due_date_text', plain('due_date_text'))}
      {csv('recipient_party_ids', 'Recipients (party IDs)', { disabled: ev.recipient_party_ids?.length === 0, placeholder: ev.recipient_party_ids?.length === 0 ? 'Unknown' : et === 'deadline_set' ? 'All eligible bidders' : 'Same as earlier request' })}
      {chk('Recipients unknown', ev.recipient_party_ids?.length === 0, c => set({ recipient_party_ids: c ? [] : null }))}
      {show('prior_due_date') && txt('prior_due_date', 'Prior due date', { mono: true, placeholder: 'YYYY-MM-DD' })}
    </div></fieldset>}

    {show('deadline_outcome') && <fieldset className="payload-group span-all"><legend>Deadline outcome</legend><div className="field-grid compact-grid">
      {sel('deadline_outcome', plain('deadline_outcome'), { options: (choices?.deadline_outcome || []).map(o => [o, choices?.deadline_outcome_labels?.[o] || o]), onChange: v => set({ deadline_outcome: v || null, ...(v === 'extended_late_bid' ? {} : { last_late_bid_date: null }) }) })}
      {(ev.deadline_outcome === 'extended_late_bid' || ev.last_late_bid_date) && txt('last_late_bid_date', 'Last accepted late bid', { mono: true, placeholder: 'YYYY-MM-DD' })}
    </div></fieldset>}

    {show('exit_reason') && <fieldset className="payload-group span-all"><legend>Exit details</legend><div className="field-grid compact-grid">
      {sel('exit_reason', plain('exit_reason'), { options: (choices?.exit_reason || []).map(o => [o, choices?.exit_reason_labels?.[o] || o]) })}
      {show('inferred_basis') && (ev.inferred || ev.inferred_basis) && sel('inferred_basis', plain('inferred_basis'), { blank: 'None', options: (choices?.inferred_basis || []).filter(o => choices.basis_event_type[o] === et) })}
    </div></fieldset>}

    {(show('conditions') || signingTerms) && <fieldset className="payload-group span-all">
      <legend>{signingTerms ? 'Consideration at signing' : 'Bid terms, signs of commitment and conditions'}</legend>
      <div className="field-grid compact-grid">
        {show('reaffirms_prior') && chk('Reaffirm the standing offer', ev.reaffirms_prior, c => set(c ? { reaffirms_prior: true, same_offer_as: ev.same_offer_as || null, upfront: null, unpriced_basis: null, stock: null, cvr: null } : { reaffirms_prior: null, same_offer_as: null }))}
        {(ev.reaffirms_prior || ev.same_offer_as || amendment) && show('same_offer_as') && sel('same_offer_as', 'Earlier offer (if ambiguous)', {
          blank: amendment ? 'All standing offers' : 'None',
          options: earlier.filter(o => WHOLE_BID_TYPES.has(o.event_type) && o.party_id === ev.party_id && o.unpriced_basis !== 'condition_only').map(o => [o.id, `${o.id} · ${o.date || o.when || ''} · ${o.party_id}`]),
        })}
        {show('alternative_to') && sel('alternative_to', plain('alternative_to'), {
          blank: 'None',
          options: earlier.filter(o => BID_TYPES.has(o.event_type) && o.party_id === ev.party_id && o.round_id === ev.round_id && o.stage === ev.stage).map(o => [o.id, `${o.id} · ${o.date || o.when || ''} · ${o.party_id}`]),
        })}
        {show('other_scope') && <>{sTxt(otherObj, 'other_scope', 'scope', 'What the bid covers')}{sTxt(otherObj, 'other_scope', 'consideration', 'Consideration')}</>}
        {!ev.reaffirms_prior && <>
          {show('upfront') && <>
            {cell('upfront', 'Upfront price kind', <SelectBox value={upfrontObj.kind} disabled={!editable} blank={signingTerms ? 'None stated here' : 'None (unpriced / inherited)'} options={signingTerms ? ['point'] : choices?.upfront_kind} onChange={v => set({ upfront: v ? { kind: v } : null, ...(v ? { unpriced_basis: null, same_offer_as: null } : {}) })}/>)}
            {upfrontObj.kind === 'point' && sNum(upfrontObj, 'upfront', 'val', 'Upfront price')}
            {['range', 'lower_bound'].includes(upfrontObj.kind) && sNum(upfrontObj, 'upfront', 'lo', 'Lowest upfront price')}
            {['range', 'upper_bound'].includes(upfrontObj.kind) && sNum(upfrontObj, 'upfront', 'hi', 'Highest upfront price')}
            {show('unpriced_basis') && sel('unpriced_basis', plain('unpriced_basis'), { blank: 'None', options: choices?.unpriced_basis, onChange: v => set({ unpriced_basis: v || null, same_offer_as: null, ...(v ? { upfront: null } : {}) }) })}
          </>}
          {cell('stock', 'Stock kind', <SelectBox value={stockObj.kind} disabled={!editable} blank={signingTerms ? 'None stated here' : 'None (inherited)'} options={(choices?.stock_kind || []).filter(k => isCohort || k !== 'varies')} onChange={v => set({ stock: v ? { kind: v } : null })}/>)}
          {stockObj.kind === 'exact' && sNum(stockObj, 'stock', 'pct', 'Stock % (0–100)')}
          {stockObj.kind === 'range' && <>{sNum(stockObj, 'stock', 'lo', 'Lowest stock %')}{sNum(stockObj, 'stock', 'hi', 'Highest stock %')}</>}
          {subCell(plain('max_value'), <NumberInput value={cvrObj.max_value} disabled={!editable} onCommit={v => setSub('cvr', { max_value: v, unquantified: null })}/>)}
          {sTxt(cvrObj, 'cvr', 'terms', 'Terms of the contingent payment')}
          <div className="field-cell span-all checkbox-row">
            {chk('No maximum stated for the contingent payment', cvrObj.unquantified, c => setSub('cvr', { unquantified: c, ...(c ? { max_value: null } : {}) }))}
            {isCohort && chk('Only some cohort members offered a contingent payment', cvrObj.cohort_partial, c => setSub('cvr', { cohort_partial: c }))}
          </div>
        </>}
        {show('conditions') && <>
          <div className="field-cell span-all checkbox-row">
            {['has_agreement_markup', 'uninvited', 'markup_withdrawn', ...(show('mixed_cohort_formality') ? ['mixed_cohort_formality'] : [])].map(k => chk(plain(k), ev[k], c => set({ [k]: c })))}
          </div>
          {subCell(plain('due_diligence'), <SelectBox value={condObj.due_diligence} disabled={!editable} blank="Select…" options={choices?.due_diligence} labels={choices?.due_diligence_labels} onChange={v => setSub('conditions', { due_diligence: v || null })}/>)}
          {(condObj.diligence_until || ['incomplete', 'not_begun'].includes(condObj.due_diligence)) && subCell('Last stated day of diligence', <Input type="date" value={text(condObj.diligence_until)} disabled={!editable} onChange={(_, d) => setSub('conditions', { diligence_until: d.value || null })}/>)}
          {['financing', 'regulatory', 'exclusivity'].map(k => subCell(plain(k), <SelectBox value={condObj[k]} disabled={!editable} blank="Select…" options={choices?.[k]} labels={choices?.[`${k}_labels`]} onChange={v => setSub('conditions', { [k]: v || null })}/>))}
          <div className="field-cell span-all checkbox-row">
            {['antitrust', 'third_party_condition', 'diligence_2wk_plus', 'reprice_or_walkaway', 'docs_only_remaining', ...(isCohort ? ['cohort_conditions_vary'] : [])].map(k => chk(plain(k), condObj[k], c => setSub('conditions', { [k]: c })))}
          </div>
        </>}
      </div>
    </fieldset>}

    {show('group_change') && <fieldset className="payload-group span-all"><legend>Bidding group change</legend><div className="field-grid compact-grid">
      {subCell('Change', <SelectBox value={gcObj.action} disabled={!editable} blank="Select…" options={choices?.group_change_action} onChange={v => setSub('group_change', { action: v || null })}/>)}
      {[['from_party_ids', 'b1, b2'], ['to_party_ids', 'b3']].map(([k, ph]) => subCell(plain(k), <CsvInput value={gcObj[k]} disabled={!editable} mono placeholder={ph} onCommit={v => setSub('group_change', { [k]: v })}/>))}
    </div></fieldset>}

    {show('activist_stance') && sel('activist_stance', plain('activist_stance'), { options: choices?.activist_stance })}
    {show('exclusivity_action') && <>{sel('exclusivity_action', plain('exclusivity_action'), { options: choices?.exclusivity_action })}{num('exclusivity_days', plain('exclusivity_days'))}</>}
    {show('info_kind') && <>{sel('info_kind', plain('info_kind'), { options: choices?.info_kind })}{csv('recipient_party_ids', plain('recipient_party_ids'), { placeholder: 'b1, b2' })}{csv('excluded_party_ids', plain('excluded_party_ids'), { placeholder: 'b3' })}</>}
    {show('material_kind') && sel('material_kind', plain('material_kind'), { options: choices?.material_kind })}
  </div>;
}

export function EventsTab({
  deal, selectedId, onSelect, onShowFiling, onOpenQuestion, onStep, onAdd,
  onMove, onDelete, onEdit, onReview, editable, dirtyFor, reviewDirty, trace,
}) {
  const docEvents = deal.doc?.events || [];
  const derivedEvents = deal.derived?.events || [];
  const items = useMemo(() => buildInterleavedEvents(docEvents, derivedEvents), [docEvents, derivedEvents]);
  const partyMap = useMemo(() => new Map((deal.doc?.parties || []).map(p => [p.id, p])), [deal.doc?.parties]);
  const derivedById = useMemo(() => new Map(derivedEvents.map(d => [d.event_id, d])), [derivedEvents]);
  const bidById = useMemo(() => new Map((deal.derived?.bids || []).map(b => [b.event_id, b])), [deal.derived?.bids]);
  const issuesByEvent = useMemo(() => {
    const m = new Map();
    const push = (id, x) => {
      if (!id) return;
      if (!m.has(id)) m.set(id, []);
      m.get(id).push(x);
    };
    for (const e of deal.validation?.mechanical_errors || []) push(e.event_id, { ...e, severity: 'error' });
    for (const w of deal.validation?.semantic_warnings || []) push(w.event_id, { ...w, severity: 'warning' });
    for (const f of deal.derived?.audit_flags || []) {
      const severity = text(f.code).startsWith('block.') ? 'error' : f.priority === 'high' ? 'warning' : 'info';
      push(f.event_id, { severity, code: f.code, message: f.message });
    }
    return m;
  }, [deal.validation, deal.derived?.audit_flags]);

  const selectedItem = items.find(it => it.id === selectedId) || items[0] || null;
  const realIndex = selectedItem?.kind === 'real' ? docEvents.findIndex(ev => ev.id === selectedItem.id) : -1;
  const editorRef = useRef(null);
  const listRef = useRef(null);
  useEffect(() => {
    if (editorRef.current) editorRef.current.scrollTop = 0;
  }, [selectedItem?.id]);
  useRevealSelected(listRef, '.event-item.selected', '.event-list', selectedItem?.id);

  const labels = deal.choices?.event_type_labels || {};
  const synCount = items.length - docEvents.length;
  const ev = selectedItem?.kind === 'real' ? selectedItem.ev : null;
  const syn = selectedItem?.kind === 'synthetic' ? selectedItem.derived : null;
  const quote = ev ? deal.event_quotes?.[ev.id] || null : null;
  const review = ev ? deal.row_review?.[ev.id] || { status: 'unreviewed' } : null;
  const linkedQs = ev ? (deal.doc?.questions || []).filter(q => Array.isArray(q.event_ids) && q.event_ids.includes(ev.id)) : [];

  return <SplitPane className="ledger-layout" name="Event list and editor" storageKey="ledger" mobileStack mobileDefaultSize={128} defaultSize={270} minStart={150} minEnd={360}>
    <div className="record-list" ref={listRef}>
      <div className="section-head">
        <h2>Events</h2><span className="head-count mono">{count(docEvents.length, 'event')}{synCount > 0 ? ` + ${synCount} inferred` : ''}</span>
        {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={() => onAdd('events')}>Add</Button>}
      </div>
      <div className="event-list">
        {items.length ? items.map(item => <EventSummary key={item.id} item={item} selected={item.id === selectedItem?.id} partyMap={partyMap} labels={labels}
          derivedEvent={derivedById.get(item.id)} derivedBid={bidById.get(item.id)} quote={item.kind === 'real' ? deal.event_quotes?.[item.id] : null}
          review={item.kind === 'real' ? deal.row_review?.[item.id] : null} hasError={item.kind === 'real' && (issuesByEvent.get(item.id) || []).some(i => i.severity === 'error')}
          trace={item.kind === 'real' ? trace : null} onClick={() => onSelect(item.id)}/>)
          : <Empty>No events in this ledger. Add the first event to begin.</Empty>}
      </div>
    </div>
    <div className="record-editor" ref={editorRef}>
      {!selectedItem ? <Empty>Select an event or add a new one.</Empty> : syn ? <div className="synthetic-inspector">
        <div className="editor-head"><div><h2><span className="synthetic-badge mono">inferred exit</span> {syn.event || syn.event_type}</h2><p><span className="mono">{syn.when || syn.sort_date}</span> · {syn.who}</p></div></div>
        <p className="section-note">The calculations added this exit{syn.inferred_basis ? ` (${plain(syn.inferred_basis).toLowerCase()})` : ''}. To change it, edit the events behind it, such as invitations, reported exits or deadlines.</p>
        {syn.source_event_id && onSelect && <p className="section-note">Triggered by event <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onSelect(syn.source_event_id)}>{syn.source_event_id}</Button></p>}
        <dl className="settings-status">{[['Event type', syn.event || syn.event_type], ['When', syn.when || syn.sort_date], ['Sort date', syn.sort_date],
          ['Party', `${syn.who || ''} (${syn.party_id || ''})`], ['Process / Round', `${syn.process_id || '—'} · ${syn.round_id || syn.stage || '—'}`],
          ['Basis', plain(syn.inferred_basis)], ['Exit by', syn.exit_actor], ['Exit reason', syn.exit_reason], ['As dropout', plain(syn.exit__inferred_as_dropout)],
          ['As censoring', plain(syn.exit__inferred_as_censoring)], ['Live bidders', formatRange(syn.live_lo, syn.live_hi)], ['Note', syn.note]]
          .filter(([, v]) => v != null && text(v).trim() !== '').map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="mono">{text(v)}</dd></div>)}</dl>
      </div> : <>
        <div className="editor-head">
          <div>
            <h2><span className="record-id mono">{ev.id}</span> {labels[ev.event_type] || ev.event_type || 'event'}</h2>
            <p><span className="mono">{ev.date || ev.when || 'Date unstated'}</span>{(ev.party_id === 'target' ? 'Target' : partyMap.get(ev.party_id)?.name || ev.party_id) ? ` · ${ev.party_id === 'target' ? 'Target' : partyMap.get(ev.party_id)?.name || ev.party_id}` : ''}</p>
          </div>
          <div className="editor-nav">
            <Button appearance="subtle" className="icon-button" aria-label="Previous event" icon={<ArrowUpIcon size={16}/>} disabled={realIndex <= 0} onClick={() => onStep(-1)}/>
            <Button appearance="subtle" className="icon-button" aria-label="Next event" icon={<ArrowDownIcon size={16}/>} disabled={realIndex < 0 || realIndex >= docEvents.length - 1} onClick={() => onStep(1)}/>
          </div>
        </div>
        {review.pending && <Message type="warning" title="This review mark is pending until the calculations can be checked again."/>}
        <RecordActions editable={editable} canUp={realIndex > 0} canDown={realIndex >= 0 && realIndex < docEvents.length - 1} onUp={() => onMove('events', ev.id, -1)} onDown={() => onMove('events', ev.id, 1)} onClone={() => onAdd('events', ev.id)} onDelete={() => onDelete('events', ev.id)}/>
        <div className="source-summary">
          {quote?.located ? <span className="source-status"><QuotesIcon size={16} className="tone-quote" aria-hidden="true"/><span>Quote located{quote.found_page && <> · <span className="mono">p. {quote.found_page}</span></>}{quote.occurrences > 1 && <> · <span className="mono">{quote.occurrences}</span> occurrences</>}</span></span>
            : ev.quote ? <span className="source-status"><WarningIcon size={16} className="tone-warning" aria-hidden="true"/><span>Quote not located in the filing</span></span>
            : <span className="source-status"><InfoIcon size={16} className="tone-muted" aria-hidden="true"/><span>No quote recorded</span></span>}
          {quote?.located && <Button appearance="secondary" onClick={() => onShowFiling(ev.id)}>Show in filing</Button>}
        </div>
        <DerivedStrip derivedEvent={derivedById.get(ev.id)} derivedBid={bidById.get(ev.id)} readings={deal.choices?.readings} onJumpEvent={onSelect}/>
        <Issues key={ev.id} issues={issuesByEvent.get(ev.id)} pageHint={deal.pages_reliable ? quote?.page_hint : null}/>
        <EventEditorForm deal={deal} ev={ev} choices={deal.choices} editable={editable} dirtyFields={dirtyFor('events', ev.id)} authors={trace?.authors?.[ev.id]} onEdit={onEdit} onOpenRevision={trace?.onOpenRevision}/>
        {linkedQs.length > 0 && <div className="reference-links"><span className="reference-label">Linked questions</span>
          {linkedQs.map(q => <Button key={q.id} appearance="subtle" className="link-button" onClick={() => onOpenQuestion(q.id)}><span className="mono">{q.id}</span>{' · '}{compact(q.question, 64)}</Button>)}
        </div>}
        <section className="review-box"><h3>Event review</h3><div className="review-fields">
          <Field label={fieldLabel('Status', reviewDirty(ev.id).has('status'))} className={reviewDirty(ev.id).has('status') ? 'is-dirty' : ''} hint="Records a reader’s judgment; it does not certify that the filing is complete.">
            <Select value={review.status || 'unreviewed'} disabled={!editable} onChange={(_, d) => onReview(ev.id, d.value)}>
              <option value="unreviewed">Unreviewed</option><option value="reviewed">Reviewed</option><option value="needs_decision">Needs decision</option>
            </Select>
          </Field>
        </div></section>
        {trace && <Comments key={ev.id} trace={trace} target={{ kind: 'row', sheet: 'events', uid: ev.id }}/>}
      </>}
    </div>
  </SplitPane>;
}

function SheetShell({ title, countText, addLabel, onAdd, name, storageKey, selectedKey, list, children }) {
  const editorRef = useRef(null);
  const listRef = useRef(null);
  useEffect(() => {
    if (editorRef.current) editorRef.current.scrollTop = 0;
  }, [selectedKey]);
  useRevealSelected(listRef, '.sheet-item.selected', null, selectedKey);
  return <div className="other-sheet">
    <div className="section-head">
      <h2>{title}</h2><span className="head-count mono">{countText}</span>
      {onAdd && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={onAdd}>{addLabel}</Button>}
    </div>
    <SplitPane className="sheet-body" name={name} storageKey={storageKey} mobileStack mobileDefaultSize={96} defaultSize={240} minStart={150} minEnd={360}>
      <div className="sheet-list" ref={listRef}>{list}</div>
      <div className="sheet-editor" ref={editorRef}>{children}</div>
    </SplitPane>
  </div>;
}

export function PartiesTab({ deal, selectedId, onSelect, onAdd, onMove, onDelete, onEdit, editable, onJumpEvent, dirtyFor, trace }) {
  const parties = deal.doc?.parties || [];
  const selected = parties.find(p => p.id === selectedId) || parties[0] || null;
  const index = parties.findIndex(p => p.id === selected?.id);
  const derivedByParty = useMemo(() => new Map((deal.derived?.parties || []).map(p => [p.party_id, p])), [deal.derived?.parties]);
  const partyEvents = useMemo(
    () => (selected ? (deal.doc?.events || []).filter(ev => ev.party_id === selected.id) : []),
    [deal.doc?.events, selected?.id],
  );
  const dp = selected ? derivedByParty.get(selected.id) : null;
  const dirty = selected ? dirtyFor('parties', selected.id) : new Set();
  const authors = selected ? trace?.authors?.[selected.id] : null;
  const set = p => onEdit('parties', selected.id, p);
  const shown = shownFields(partyGroups(selected?.role, selected?.bidder_type));

  return <SheetShell title="Parties" countText={count(parties.length, 'party', 'parties')} addLabel="Add party" onAdd={editable ? () => onAdd('parties') : null}
    name="Parties list and editor" storageKey="sheet.parties" selectedKey={selected?.id}
    list={<>{parties.map(p => <button key={p.id} type="button" className={`sheet-item ${p.id === selected?.id ? 'selected' : ''}`} onClick={() => onSelect('parties', p.id)}>
      <span className="sheet-item-head"><strong className="mono">{p.id} · {p.name}</strong><RowMarks trace={trace} uid={p.id}/></span>
      <span className="sheet-item-body">{[p.role, p.bidder_type, derivedByParty.get(p.id)?.whole_bid_count ? count(derivedByParty.get(p.id).whole_bid_count, 'bid') : ''].filter(Boolean).join(' · ')}</span>
    </button>)}{!parties.length && <Empty>No parties recorded.</Empty>}</>}>
    {selected ? <>
      <div className="editor-head"><h3><span className="mono">{selected.id}</span> · {selected.name || 'New party'}</h3></div>
      <RecordActions editable={editable} canUp={index > 0} canDown={index < parties.length - 1} onUp={() => onMove('parties', selected.id, -1)} onDown={() => onMove('parties', selected.id, 1)} onDelete={() => onDelete('parties', selected.id)}/>
      {dp && <DerivedBar items={[['Whole bids', dp.whole_bid_count ?? 0], ['Formal (T1)', dp.formal_bid_count_t1 ?? 0], ['Other-scope', dp.other_scope_bid_count ?? 0], dp.is_acquirer && ['Winner', 'Acquirer']]}/>}
      <div className="field-grid">
        <Cell label="Name" dirty={dirty.has('name')} author={authors?.name} onOpenRevision={trace?.onOpenRevision}><Input value={text(selected.name)} disabled={!editable} onChange={(_, d) => set({ name: d.value })}/></Cell>
        <Cell label="Role" dirty={dirty.has('role')} author={authors?.role} onOpenRevision={trace?.onOpenRevision}><SelectBox value={selected.role} disabled={!editable} options={deal.choices?.role} onChange={v => set({ role: v, ...hiddenClears(selected, partyGroups(v, selected.bidder_type)) })}/></Cell>
        {shown.has('bidder_type') && <Cell label="Bidder type" dirty={dirty.has('bidder_type')}><SelectBox value={selected.bidder_type} disabled={!editable} blank="Select…" options={(deal.choices?.bidder_type || []).map(t => [t, deal.choices?.bidder_type_labels?.[t] || t])} onChange={v => set({ bidder_type: v || null, ...hiddenClears(selected, partyGroups(selected.role, v || null)) })}/></Cell>}
        <Cell label="Ownership" dirty={dirty.has('ownership')}><SelectBox value={selected.ownership} disabled={!editable} blank="Unstated" options={deal.choices?.ownership} onChange={v => set({ ownership: v || null })}/></Cell>
        <div className="field-cell span-all checkbox-row">
          {shown.has('scope_only_partial') && <Checkbox label={plain('scope_only_partial')} checked={Boolean(selected.scope_only_partial)} disabled={!editable} onChange={(_, d) => set({ scope_only_partial: Boolean(d.checked) })}/>}
          <Checkbox label={plain('non_us')} checked={Boolean(selected.non_us)} disabled={!editable} onChange={(_, d) => set({ non_us: Boolean(d.checked) })}/>
        </div>
        <Cell label="Aliases (comma-separated)"><CsvInput value={selected.aliases} disabled={!editable} onCommit={v => set({ aliases: v })}/></Cell>
        <Cell label="Advisers (comma-separated)"><CsvInput value={selected.advisers} disabled={!editable} onCommit={v => set({ advisers: v })}/></Cell>
        {shown.has('type_bound_note') && <Cell label={plain('type_bound_note')}><Input value={text(selected.type_bound_note)} disabled={!editable} onChange={(_, d) => set({ type_bound_note: d.value || null })}/></Cell>}
        <Cell label="Note" spanAll><Textarea value={text(selected.note)} disabled={!editable} resize="none" className="resizable-textarea" rows={2} onChange={(_, d) => set({ note: d.value || null })}/></Cell>
      </div>
      {partyEvents.length > 0 && <div className="reference-links"><span className="reference-label">Events ({partyEvents.length})</span>
        {partyEvents.map(ev => <Button key={ev.id} appearance="subtle" className="link-button" onClick={() => onJumpEvent(ev.id)}><span className="mono">{ev.id}</span>{' '}{ev.date || ev.when || ''} · {deal.choices?.event_type_labels?.[ev.event_type] || ev.event_type}</Button>)}
      </div>}
      {trace && <Comments key={`parties:${selected.id}`} trace={trace} target={{ kind: 'row', sheet: 'parties', uid: selected.id }}/>}
    </> : <Empty>Select a party or add one.</Empty>}
  </SheetShell>;
}

export function RoundsTab({ deal, selectedId, onSelect, onJumpEvent }) {
  const rounds = deal.derived?.rounds || [];
  const selected = rounds.find(r => r.round_id === selectedId) || rounds[0] || null;
  const openEvents = useMemo(() => {
    const m = new Map();
    for (const ev of deal.doc?.events || []) if (ev.event_type === 'round_opened' && ev.round_id && !m.has(ev.round_id)) m.set(ev.round_id, ev);
    return m;
  }, [deal.doc?.events]);
  const openEv = selected && openEvents.get(selected.round_id);
  const details = selected ? [[plain('opening_trigger'), plain(selected.opening_trigger)], ['Most live bidders in round', selected.live_max_hi], ['Who was in', selected.who_was_in],
    ['Invited (party IDs)', selected.invited_party_ids], ['Due dates', selected.due_dates], ['Due dates reached', selected.due_dates_reached],
    ['Bidders who bid', selected.bidders_bid], ['Note', selected.how_opened]].filter(([, v]) => v != null && text(v).trim() !== '') : [];

  return <SheetShell title="Rounds" countText={count(rounds.length, 'round')} name="Rounds list and inspector" storageKey="sheet.rounds" selectedKey={selected?.round_id}
    list={<>{rounds.map(r => <button key={r.round_id} type="button" className={`sheet-item ${r.round_id === selected?.round_id ? 'selected' : ''}`} onClick={() => onSelect('rounds', r.round_id)}>
      <span className="sheet-item-head"><strong className="mono">{r.round_id} · {r.process_id} / Round {r.round}</strong></span>
      <span className="sheet-item-body">{[r.finality || r.finality_code, r.opened, r.how_opened].filter(Boolean).join(' · ')}</span>
    </button>)}{!rounds.length && <Empty>No numbered rounds were calculated for this deal.</Empty>}</>}>
    {selected ? <>
      <div className="editor-head">
        <div><h3><span className="mono">{selected.round_id}</span> · {selected.process_id} / Round {selected.round}</h3><p><span className="mono">{selected.opened || '—'}</span>{selected.finality ? ` · ${selected.finality}` : ''}</p></div>
        {openEv && onJumpEvent && <Button appearance="secondary" onClick={() => onJumpEvent(openEv.id)}>Opening event {openEv.id}</Button>}
      </div>
      {(deal.derived?.deadlines || []).filter(d => d.round_id === selected.round_id && d.request_id).map(d => <div key={d.setting_event_id} className="process-card">
        <strong>{d.due_date || d.due_date_text} · {d.deadline_outcome_excel || text(d.due_date_status).replaceAll('_', ' ')}</strong>
        <p>{d.recipient_names}{d.extended_party_ids && ` · Extra time for ${d.extended_party_ids}`}</p>
        {[['Notice', d.setting_event_id], ['Outcome', d.is_reached ? d.event_id : null], ['By deadline', d.response_ids], ['Accepted late', d.late_bid_ids], ['Timing uncertain', d.uncertain_timing_ids]].map(([k, ids]) => ids && <div key={k}>
          {k} {ids.split('; ').map(id => <Button key={id} appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(id)}>{id}</Button>)}
        </div>)}
      </div>)}
      <p className="section-note">Open the first event to review the round, its invitations and its exclusions.</p>
      <DerivedBar items={[['Live at open', formatRange(selected.live_open_lo, selected.live_open_hi)], ['Admitted', formatRange(selected.admitted_lo, selected.admitted_hi)], ['Bids received', selected.bids_received || '—'], ['Deadline outcome', selected.deadline_outcome || '—']]}/>
      <dl className="settings-status">{details.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="mono">{text(v)}</dd></div>)}</dl>
    </> : <Empty>Select a round to see its calculated values.</Empty>}
  </SheetShell>;
}

export function QuestionsTab({ deal, selectedId, onSelect, onAdd, onMove, onDelete, onEdit, editable, onJumpEvent, dirtyFor, trace }) {
  const questions = deal.doc?.questions || [];
  const eventsById = useMemo(() => new Map((deal.doc?.events || []).map(ev => [ev.id, ev])), [deal.doc?.events]);
  const selected = questions.find(q => q.id === selectedId) || questions[0] || null;
  const index = questions.findIndex(q => q.id === selected?.id);
  const dirty = selected ? dirtyFor('questions', selected.id) : new Set();
  const set = p => onEdit('questions', selected.id, p);

  return <SheetShell title="Questions" countText={count(questions.length, 'question')} addLabel="Add question" onAdd={editable ? () => onAdd('questions') : null}
    name="Questions list and editor" storageKey="sheet.questions" selectedKey={selected?.id}
    list={<>{questions.map(q => <button key={q.id} type="button" className={`sheet-item ${q.id === selected?.id ? 'selected' : ''}`} onClick={() => onSelect('questions', q.id)}>
      <span className="sheet-item-head"><strong className="mono">{q.id} · {q.kind || 'substantive'}</strong><RowMarks trace={trace} uid={q.id}/></span>
      <span className="sheet-item-body" title={text(q.question)}>{text(q.question)}</span>
    </button>)}{!questions.length && <Empty>No open questions recorded.</Empty>}</>}>
    {selected ? <>
      <div className="editor-head"><h3><span className="mono">{selected.id}</span> · {selected.kind || 'question'}</h3></div>
      <RecordActions editable={editable} canUp={index > 0} canDown={index < questions.length - 1} onUp={() => onMove('questions', selected.id, -1)} onDown={() => onMove('questions', selected.id, 1)} onDelete={() => onDelete('questions', selected.id)}/>
      <div className="field-grid">
        <Cell label="Kind" dirty={dirty.has('kind')}><SelectBox value={selected.kind} disabled={!editable} options={deal.choices?.question_kind || ['substantive', 'process']} onChange={v => set({ kind: v })}/></Cell>
        <Cell label="Pages (comma-separated)"><CsvInput value={selected.pages} disabled={!editable} mono onCommit={v => set({ pages: v })}/></Cell>
        <Cell label="Event IDs (comma-separated)"><CsvInput value={selected.event_ids} disabled={!editable} mono placeholder="e1, e2" onCommit={v => set({ event_ids: v })}/></Cell>
        <Cell label="Omitted source reference"><Input value={text(selected.omitted_source_ref)} disabled={!editable} onChange={(_, d) => set({ omitted_source_ref: d.value || null })}/></Cell>
        {[['question', 'Question', 2], ['recommended_answer', 'Recommended answer', 2], ['rationale', 'Rationale', 3], ['impact', 'Impact', 2]].map(([k, l, rows]) =>
          <Cell key={k} label={l} spanAll><Textarea value={text(selected[k])} disabled={!editable} resize="none" className="resizable-textarea" rows={rows} onChange={(_, d) => set({ [k]: d.value })}/></Cell>)}
      </div>
      {Array.isArray(selected.event_ids) && selected.event_ids.length > 0 && (
        <div className="reference-links">
          <span className="reference-label">Referenced events</span>
          {selected.event_ids.map(eid => {
            const ev = eventsById.get(eid);
            return (
              <Button key={eid} appearance="subtle" className="link-button" onClick={() => onJumpEvent(eid)}>
                <span className="mono">{eid}</span>
                {ev ? ` · ${deal.choices?.event_type_labels?.[ev.event_type] || ev.event_type}` : ''}
              </Button>
            );
          })}
        </div>
      )}
      {trace && <Comments key={`questions:${selected.id}`} trace={trace} target={{ kind: 'row', sheet: 'questions', uid: selected.id }}/>}
    </> : <Empty>Select a question or add one.</Empty>}
  </SheetShell>;
}

const DEAL_FIELDS = [
  { k: 'target_name', l: 'Target name', author: true },
  { k: 'target_short_name', l: 'Target short name', placeholder: 'Target', nullable: true },
  { k: 'acquirer_type_note', l: 'Acquirer type note', spanAll: true, nullable: true },
  { k: 'agreed_consideration', l: 'Agreed consideration', spanAll: true },
  { k: 'agreed_upfront_price', l: 'Agreed upfront price', type: 'num' },
  { k: 'agreed_stock_pct', l: 'Agreed stock %', type: 'num' },
  { k: 'agreed_cvr_max', l: 'Agreed maximum contingent payment', type: 'num' },
  { k: 'filing_type', l: 'Filing type', mono: true },
  { k: 'filing_date', l: 'Filing date', mono: true, placeholder: 'YYYY-MM-DD' },
  { k: 'background_pages', l: 'Background pages', mono: true },
  { k: 'currency', l: 'Currency (leave empty for USD)', mono: true, placeholder: 'USD', nullable: true },
  { k: 'price_unit', l: 'Price unit (leave empty for per share)', type: 'select', blank: 'Default (per share)', choice: 'price_unit', nullable: true },
  { k: 'price_unit_note', l: 'Price unit note', spanAll: true, nullable: true },
  { k: 'earlier_approaches', l: 'Earlier approaches', type: 'area', rows: 2, spanAll: true, nullable: true },
  { k: 'non_whole_scope_note', l: 'Note on bids for part of the company', spanAll: true, nullable: true },
  { k: 'account', l: 'Account (4–6 sentence summary)', type: 'area', rows: 4, spanAll: true },
];

export function DealTab({
  deal, editable, onEditDeal: setD, onEditProcess, onAddProcess, onDeleteProcess,
  dirtyDeal, dirtyFor, trace,
}) {
  const d = deal.doc?.deal || {};
  const dd = deal.derived?.deal || null;
  const processes = deal.doc?.processes || [];
  const advisers = Array.isArray(d.advisers) ? d.advisers : [];
  const adviserRoles = deal.choices?.adviser_role || ['financial', 'legal'];
  const derivedProcs = useMemo(() => new Map((deal.derived?.processes || []).map(p => [p.process_id, p])), [deal.derived?.processes]);
  const authors = trace?.authors?.deal || {};
  const setAdvisers = next => setD({ advisers: next.length ? next : null });
  const updateAdv = (idx, patch) => setAdvisers(advisers.map((a, i) => {
    if (i !== idx) return a;
    const m = { ...a, ...patch };
    for (const [k, v] of Object.entries(m)) if (v === null) delete m[k];
    return m;
  }));

  return <div className="deal-tab paper-column">
    <div className="section-head"><h2>Deal &amp; processes</h2><span className="head-count mono">{deal.schema_version || 'Format unknown'}</span></div>
    {dd && <DerivedBar items={[
      ['Acquirer', dd.acquirer ? `${dd.acquirer}${dd.acquirer_id ? ` (${dd.acquirer_id})` : ''}` : '—'], ['Signed', dd.merger_signed || '—'],
      ['Announced', dd.merger_announced || '—'], ['Initiation', dd.initiation_excel || dd.initiation || '—'], ['Auction screen', dd.auction_screen || '—'],
      ['Whole bids', `${dd.whole_bid_count ?? 0} (${dd.formal_bid_count_t1 ?? 0} T1)`], ['In estimation sample', dd.estimation_sample ? 'Yes' : 'No'],
      dd.target_financial_advisers && ['Fin. advisers', dd.target_financial_advisers, true], dd.target_legal_advisers && ['Legal advisers', dd.target_legal_advisers, true],
    ]}/>}
    <div className="field-grid">{DEAL_FIELDS.map(f => {
      const ctrl = f.type === 'num' ? <NumberInput value={d[f.k]} disabled={!editable} onCommit={v => setD({ [f.k]: v })}/>
        : f.type === 'select' ? <SelectBox value={d[f.k]} disabled={!editable} blank={f.blank} options={deal.choices?.[f.choice]} onChange={v => setD({ [f.k]: v || null })}/>
        : f.type === 'area' ? <Textarea value={text(d[f.k])} disabled={!editable} resize="none" className="resizable-textarea" rows={f.rows} onChange={(_, v) => setD({ [f.k]: f.nullable ? (v.value || null) : v.value })}/>
        : <Input input={f.mono ? { className: 'mono' } : undefined} value={text(d[f.k])} disabled={!editable} placeholder={f.placeholder} onChange={(_, v) => setD({ [f.k]: f.nullable ? (v.value || null) : v.value })}/>;
      return <Cell key={f.k} label={f.l} dirty={dirtyDeal.has(f.k)} spanAll={f.spanAll} author={f.author ? authors[f.k] : null} onOpenRevision={trace?.onOpenRevision}>{ctrl}</Cell>;
    })}</div>

    <div className="section-head processes-head">
      <h3>Target advisers{dirtyDeal.has('advisers') && <span className="edited-mark" aria-hidden="true"> · edited</span>}</h3>
      <span className="head-count mono">{count(advisers.length, 'adviser')}</span>
      {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={() => setAdvisers([...advisers, { name: '', role: adviserRoles[0] || 'financial' }])}>Add adviser</Button>}
    </div>
    {!advisers.length && <p className="section-note">No target financial or legal advisers recorded.</p>}
    {advisers.map((adv, idx) => <article key={idx} className="process-card">
      <div className="process-card-head">
        <strong>{adv.name || `Adviser ${idx + 1}`}</strong><span className="mono tone-muted">{adv.role || 'financial'}</span>
        {editable && <Button appearance="subtle" className="danger" icon={<TrashIcon size={14}/>} onClick={() => setAdvisers(advisers.filter((_, i) => i !== idx))}>Remove</Button>}
      </div>
      <div className="field-grid compact-grid">
        <Cell label="Name"><Input value={text(adv.name)} disabled={!editable} placeholder="e.g. Goldman Sachs" onChange={(_, v) => updateAdv(idx, { name: v.value })}/></Cell>
        <Cell label="Role"><SelectBox value={adv.role || adviserRoles[0]} disabled={!editable} options={adviserRoles} onChange={v => updateAdv(idx, { role: v })}/></Cell>
        <Cell label="Engaged date (optional)"><Input input={{ className: 'mono' }} value={text(adv.engaged_date)} disabled={!editable} placeholder="YYYY-MM-DD or approx" onChange={(_, v) => updateAdv(idx, { engaged_date: v.value || null })}/></Cell>
        <Cell label="Note (optional)"><Input value={text(adv.note)} disabled={!editable} placeholder="e.g. Special Committee adviser" onChange={(_, v) => updateAdv(idx, { note: v.value || null })}/></Cell>
      </div>
    </article>)}

    <div className="section-head processes-head">
      <h3>Sale processes</h3>
      <span className="head-count mono">{count(processes.length, 'process', 'processes')}</span>
      {editable && <Button appearance="secondary" icon={<PlusIcon size={16}/>} onClick={onAddProcess}>Add process</Button>}
    </div>
    {processes.map(proc => {
      const dp = derivedProcs.get(proc.id);
      const pDirty = dirtyFor('processes', proc.id);
      const setP = p => onEditProcess('processes', proc.id, p);
      return <article key={proc.id} className="process-card">
        <div className="process-card-head">
          <strong className="mono">{proc.id} · Process {proc.process_num}</strong>
          {dp && <span className="mono tone-muted">{[dp.process_outcome, dp.acquirer, dp.merger_signed, dp.initiation_excel || dp.initiation, dp.auction_screen, dp.estimation_sample ? 'Included' : 'Excluded'].filter(Boolean).join(' · ')}</span>}
          {editable && processes.length > 1 && <Button appearance="subtle" className="danger" icon={<TrashIcon size={14}/>} onClick={() => onDeleteProcess('processes', proc.id)}>Delete</Button>}
        </div>
        <div className="field-grid compact-grid">
          <Cell label={plain('process_num')} dirty={pDirty.has('process_num')}><NumberInput integer value={proc.process_num} disabled={!editable} onCommit={v => setP({ process_num: v, ...hiddenClears(proc, processGroups(v)) })}/></Cell>
          {shownFields(processGroups(proc.process_num)).has('restart_basis') && <>
            <Cell label={plain('restart_basis')}><SelectBox value={proc.restart_basis} disabled={!editable} blank="Select…" options={deal.choices?.restart_basis} onChange={v => setP({ restart_basis: v || null })}/></Cell>
            <Cell label={plain('last_acquirer_contact_date')}><Input input={{ className: 'mono' }} value={text(proc.last_acquirer_contact_date)} disabled={!editable} placeholder="YYYY-MM-DD" onChange={(_, v) => setP({ last_acquirer_contact_date: v.value || null })}/></Cell>
          </>}
          <Cell label={plain('initiation_note')} spanAll><Input value={text(proc.initiation_note)} disabled={!editable} onChange={(_, v) => setP({ initiation_note: v.value || null })}/></Cell>
        </div>
        {trace && <Comments key={`processes:${proc.id}`} trace={trace} target={{ kind: 'row', sheet: 'processes', uid: proc.id }} heading={`Comments (${proc.id})`}/>}
      </article>;
    })}
  </div>;
}
