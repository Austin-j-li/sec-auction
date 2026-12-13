import React, { useEffect, useState } from 'react';
import { Button, Field, Select } from '@fluentui/react-components';
import { ArrowClockwiseIcon, CaretRightIcon, DownloadSimpleIcon, MinusIcon, PlusIcon, XCircleIcon } from '@phosphor-icons/react';
import Comments from './Comments';
import { count, text } from './api';
import { exportLinks } from './downloads';
import { Dot, Empty, Loading, SeverityGlyph } from './ui';
import { importCheckText, liveCheckText } from './runs';

function labelStatus(value) { return text(value).replaceAll('_', ' '); }
export function friendlyDate(value) {
  if (!value) return '';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? text(value) : d.toLocaleString();
}

const VERDICT_TONE = { pass: 'success', pass_with_warnings: 'warning', fail: 'error', error: 'error' };
const CHANGE_TYPE = { update: 'Update', insert: 'Insert', delete: 'Delete', move: 'Move', decision: 'Review mark' };

function HardBlocksPanel({ deal, onJumpEvent }) {
  const blockFlags = (deal.derived?.audit_flags || []).filter(flag => text(flag.code).startsWith('block.'));
  const deriveError = deal.derived?.error;
  if (!deal.blocked && !blockFlags.length && !deriveError) {
    return <section className="review-status-line" aria-label="Hard blocks">
      <Dot tone="success"/>
      <strong>Hard blocks</strong>
      <span className="mono tone-muted">No errors in this ledger. Each process has its own eligibility decision.</span>
    </section>;
  }
  return <section className="hard-blocks-panel" role="alert" aria-label="Hard blocks">
    <div className="hard-blocks-head">
      <XCircleIcon size={18} className="tone-error" aria-hidden="true"/>
      <h3>Hard blocks — excluded from estimation store</h3>
      <span className="mono tone-error">{count(blockFlags.length + (deriveError ? 1 : 0) + (deal.check?.errors || 0), 'blocker')}</span>
    </div>
    <p className="fine-print">{deal.compatible === false ? 'This version uses a historical schema. Its JSON remains available.' : 'Resolve the errors below before sign-off.'}</p>
    {deriveError && <div className="hard-block-error mono">DeriveError: {deriveError}</div>}
    {blockFlags.length > 0 && <ul className="flag-list">
      {blockFlags.map((flag, idx) => <li key={flag.flag_id || idx}>
        <code className="issue-code tone-error">{flag.code}</code>
        {flag.event_id && onJumpEvent && <Button appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(flag.event_id)}>{flag.event_id}</Button>}
        <span className="flag-detail">{[flag.who, flag.message].filter(Boolean).join(' · ')}</span>
      </li>)}
    </ul>}
  </section>;
}

function ValidationPanel({ deal, onJumpEvent }) {
  const validation = deal.validation || {};
  const check = deal.check || {};
  const errors = validation.mechanical_errors || [];
  const warnings = validation.semantic_warnings || [];
  const quoteStats = validation.quote_stats || {};
  const status = validation.status || check.status || 'not checked';
  const selected = deal.workspace?.selected_version;
  const original = selected && selected !== 'working' ? deal.versions?.find(version => version.id === selected) : null;
  const eventsById = new Set((deal.doc?.events || []).map(ev => ev.id));

  return <details className="mechanical-panel" open={errors.length > 0 || undefined}>
    <summary title={liveCheckText(check)}>
      <CaretRightIcon size={16} className="caret" aria-hidden="true"/>
      <span className="summary-title">Validation</span>
      <span className="summary-meta mono">
        <span className={errors.length > 0 ? 'tone-error' : ''}>{count(errors.length, 'error')}</span>
        {' · '}{count(warnings.length, 'warning')}
        {quoteStats.checked && <> · {quoteStats.matched}/{quoteStats.total_events} quotes matched</>}
        {' · '}
        <span className={`verdict tone-${VERDICT_TONE[status] || 'muted'}`}><Dot tone={VERDICT_TONE[status] || 'muted'}/> {labelStatus(status)}</span>
      </span>
    </summary>
    <div className="mechanical-content">
      <p className="checker-lines mono">{liveCheckText(check)}{original && <><br/>{importCheckText(original.checker)}</>}</p>
      {quoteStats.checked && <p className="fine-print mono">Verbatim quotes: {quoteStats.matched} matched, {quoteStats.unmatched} unmatched out of {quoteStats.total_events}.</p>}
      {errors.length > 0 && <>
        <h4 className="block-label tone-error">Mechanical errors ({errors.length})</h4>
        <ul className="issue-list">
          {errors.map((issue, i) => <li key={i} className="issue error">
            <SeverityGlyph severity="error" size={16}/>
            <code className="issue-code">
              {issue.event_id && eventsById.has(issue.event_id) && onJumpEvent
                ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(issue.event_id)}>{issue.event_id}</Button>
                : issue.path && <span className="issue-location">{issue.path} · </span>}
              {issue.code}
            </code>
            <span className="issue-message">{issue.message}</span>
          </li>)}
        </ul>
      </>}
      {warnings.length > 0 && <>
        <h4 className="block-label">Semantic warnings ({warnings.length})</h4>
        <ul className="issue-list">
          {warnings.map((issue, i) => <li key={i} className="issue warning">
            <SeverityGlyph severity="warning" size={16}/>
            <code className="issue-code">
              {issue.event_id && eventsById.has(issue.event_id) && onJumpEvent
                ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(issue.event_id)}>{issue.event_id}</Button>
                : issue.path && <span className="issue-location">{issue.path} · </span>}
              {issue.code}
            </code>
            <span className="issue-message">{issue.message}</span>
          </li>)}
        </ul>
      </>}
      {!errors.length && !warnings.length && <p>No validation errors or warnings.</p>}
    </div>
  </details>;
}

function AuditFlagList({ flags, eventsById, onJumpEvent }) {
  return <ul className="flag-list">
    {flags.map((flag, i) => <li key={flag.flag_id || i}>
      <code className={`issue-code ${flag.priority === 'high' ? 'tone-warning' : ''}`}>{flag.code}</code>
      {flag.event_id && eventsById.has(flag.event_id) && onJumpEvent
        ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(flag.event_id)}>{flag.event_id}</Button>
        : flag.event_id && <span className="flag-location mono">{flag.event_id}</span>}
      <span className="flag-detail">{[flag.who, flag.message].filter(Boolean).join(' · ')}</span>
    </li>)}
  </ul>;
}

function AuditFlagsPanel({ deal, onJumpEvent }) {
  const [showLow, setShowLow] = useState(false);
  useEffect(() => { setShowLow(false); }, [deal?.slug, deal?.workspace?.selected_version]);
  const allFlags = (deal.derived?.audit_flags || []).filter(flag => !text(flag.code).startsWith('block.'));
  const highFlags = allFlags.filter(flag => flag.priority === 'high');
  const medFlags = allFlags.filter(flag => flag.priority === 'medium');
  const lowFlags = allFlags.filter(flag => flag.priority !== 'high' && flag.priority !== 'medium');
  const eventsById = new Set((deal.doc?.events || []).map(ev => ev.id));
  const summaryParts = [
    highFlags.length ? count(highFlags.length, 'high') : '',
    medFlags.length ? count(medFlags.length, 'medium') : '',
    lowFlags.length ? `${lowFlags.length} low${showLow ? '' : ' hidden'}` : '',
  ].filter(Boolean);

  return <details className="mechanical-panel must-flag-panel" open={highFlags.length > 0 || medFlags.length > 0 || undefined}>
    <summary>
      <CaretRightIcon size={16} className="caret" aria-hidden="true"/>
      <span className="summary-title">Audit flags (derive.py)</span>
      <span className="summary-meta mono">{summaryParts.length ? summaryParts.join(' · ') : '0 flags'}</span>
    </summary>
    <div className="mechanical-content">
      <p className="fine-print">High- and medium-priority flags from deterministic derivation appear open by default. Lower-priority flags stay collapsed until expanded.</p>
      {!allFlags.length && <p>No non-blocking audit flags in this version.</p>}
      {highFlags.length > 0 && <section className="flag-group">
        <h4 className="block-label tone-warning">High priority <span className="mono">({highFlags.length})</span></h4>
        <AuditFlagList flags={highFlags} eventsById={eventsById} onJumpEvent={onJumpEvent}/>
      </section>}
      {medFlags.length > 0 && <section className="flag-group">
        <h4 className="block-label">Medium priority <span className="mono">({medFlags.length})</span></h4>
        <AuditFlagList flags={medFlags} eventsById={eventsById} onJumpEvent={onJumpEvent}/>
      </section>}
      {lowFlags.length > 0 && <div className="flag-low-wrap">
        <Button appearance="subtle" className="link-button flag-toggle" onClick={() => setShowLow(v => !v)}>
          {showLow ? `Hide ${count(lowFlags.length, 'low-priority flag')}` : `Show ${count(lowFlags.length, 'low-priority flag')}`}
        </Button>
        {showLow && <div className="flag-low-section">
          <AuditFlagList flags={lowFlags} eventsById={eventsById} onJumpEvent={onJumpEvent}/>
        </div>}
      </div>}
    </div>
  </details>;
}

function ReviewPriorities({ deal, onJumpEvent, onOpenTab }) {
  const derived = deal.derived || {};
  const parties = new Map((deal.doc?.parties || []).map(p => [p.id, p]));
  const events = new Map((derived.events || []).map(ev => [ev.event_id, ev]));
  const groups = new Map();
  const add = (title, id) => {
    if (!groups.has(title)) groups.set(title, new Set());
    if (id) groups.get(title).add(id);
  };
  const first = new Set();
  const offers = new Map();
  const source = new Map((deal.doc?.events || []).map(ev => [ev.id, ev]));
  for (const ev of events.values()) {
    const type = ev.event_type, id = ev.source_event_id || ev.event_id;
    const raw = source.get(id);
    const party = parties.get(ev.party_id);
    const unknown = !party?.bidder_type || party.bidder_type === 'unknown';
    if (deal.row_review?.[id]?.status === 'needs_decision') add('Needs a decision', id);
    if (['contact', 'target_interest', 'bidder_interest', 'nda_signed'].includes(type)) {
      const key = ev.process_id + (type === 'nda_signed' ? 'nda' : 'outreach');
      if (!first.has(key)) add('First contact and NDAs', id);
      first.add(key);
    }
    if (['round_opened', 'process_restarted', 'process_terminated', 'target_sale_decision', 'stage_admission',
         'dropped_by_target', 'exclusivity_changed'].includes(type) && !ev.is_synthetic) add('Process and round boundaries', id);
    if (['deadline', 'deadline_set', 'deadline_revised'].includes(type) ||
      ['preferred_bidder', 'admission_refused', 'target_requirement'].includes(raw?.material_kind) ||
      (['round_opened', 'other_material_event', 'dropped_by_target', 'stage_admission'].includes(type) &&
        /\b(board|committee)\b/i.test(raw?.quote || ''))) add('Deadlines and board or committee actions', id);
    if (['merger_agreement_signed', 'merger_announced'].includes(type)) add('Signing and public announcement', id);
    if (type === 'nda_signed' && (ev.count_point == null || ev.count_lo !== ev.count_hi ||
      (party?.role === 'cohort' && (unknown || party.bidder_type === 'mixed')))) add('NDA count or bidder mix', id);
    if (unknown && (ev.whole_company_signing || ev.T0 === 'Formal' || ev.T1 === 'Formal')) add('Unknown winner or formal bidder type', id);
    if (ev.exit_actor && (ev.inferred || !ev.exit_reason_code || ev.exit_reason_code === 'not_stated')) add('Inferred exits or unstated reasons', id);
    if (ev.T0 === 'Formal' && /\b(IOIs?|indications? of interest)\b/i.test(ev.quote + ' ' + ev.note)) add('Formal indications of interest', id);
    if (BID_REVIEW.has(type)) add('Bid commitment', id);
    if (type === 'bid' && raw && !raw.alternative_to && !raw.reaffirms_prior && raw.upfront) {
      const key = [ev.process_id, ev.party_id, ev.date_from, ev.date_to, ev.price_low, ev.price_high].join('|');
      if (offers.has(key)) {
        add('Possible duplicate offers', offers.get(key));
        add('Possible duplicate offers', id);
      }
      offers.set(key, id);
    }
    if (type === 'other_scope_bid' || (raw?.unpriced_basis && raw.unpriced_basis !== 'condition_only') || raw?.cvr)
      add('Scope, units and contingent payments', id);
    if (ev.date_from !== ev.date_to || !ev.date_from) add('Order of events with uncertain dates', id);
  }
  for (const d of derived.deadlines || []) {
    if (d.request_id && !d.is_reached) add('Deadlines and board or committee actions', d.setting_event_id);
    if (d.uncertain_timing_ids) add('Response timing near the deadline', d.event_id);
  }
  for (const row of deal.workbook?.rows || []) {
    const c = row.comparison;
    if (c.status !== 'agree' || c.agree_T1 === 'N' || c.agree_all_cash === 'N' || c.per_share_match === 'differs')
      for (const id of row.event_ids) add('Differences from the workbook', id);
  }
  const noWhole = (derived.processes || []).some(p => !p.whole_bid_count);
  const advisers = deal.doc?.deal?.advisers || [];
  const names = advisers.map(a => a.name?.trim().toLowerCase());
  const duplicateAdviser = new Set(names).size < names.length;
  const unclearClient = advisers.some(a => /\b(unknown|unclear|unspecified|uncertain)\b/i.test(a.note || ''));
  const units = deal.doc?.deal?.price_unit_note || (deal.doc?.deal?.price_unit && deal.doc.deal.price_unit !== 'per_share');
  if (!events.size) return null;
  return <section className="review-priorities" aria-label="Research review">
    <h3>Research review</h3>
    <p className="fine-print">Open an event to see its evidence. For inferred exits, the link opens the event that caused the deduction.</p>
    {[...groups].map(([title, ids]) => <div className="review-links" key={title}>
      <strong>{title}</strong>
      <span>{[...ids].map(id => {
        const ev = events.get(id);
        const reviewed = deal.row_review?.[id]?.status === 'reviewed';
        return <button key={id} className={'mono' + (reviewed ? ' checked' : '')} type="button"
          title={[ev?.when, ev?.who, ev?.event, ev?.deadline_outcome, ev?.conditions_basis, reviewed && 'Reviewed'].filter(Boolean).join(' · ')}
          onClick={() => onJumpEvent(id)}>{reviewed ? '✓ ' : ''}{id}</button>;
      })}</span>
    </div>)}
    <div className="review-links"><strong>Deal and advisers</strong><span>
      <button type="button" onClick={() => onOpenTab('deal')}>{noWhole ? 'Process without whole-company bids' : 'Process outcomes and units'}</button>
      {units && <button type="button" onClick={() => onOpenTab('deal')}>Check offer units and currency</button>}
      {duplicateAdviser && <button type="button" onClick={() => onOpenTab('deal')}>Possible duplicate advisers</button>}
      {unclearClient && <button type="button" onClick={() => onOpenTab('deal')}>Unclear adviser affiliation</button>}
      <button type="button" onClick={() => onOpenTab('parties')}>Bidder types and adviser affiliations</button>
    </span></div>
  </section>;
}
const BID_REVIEW = new Set(['bid', 'other_scope_bid']);

export function ReviewTab({ deal, onJumpEvent, onOpenTab, trace }) {
  return <div className="review-tab paper-column">
    <div className="section-head">
      <h2>Review</h2>
    </div>
    <HardBlocksPanel deal={deal} onJumpEvent={onJumpEvent}/>
    <ValidationPanel deal={deal} onJumpEvent={onJumpEvent}/>
    <ReviewPriorities deal={deal} onJumpEvent={onJumpEvent} onOpenTab={onOpenTab}/>
    <AuditFlagsPanel deal={deal} onJumpEvent={onJumpEvent}/>
    {trace && <div className="discussion"><Comments trace={trace} target={{ kind: 'deal' }} heading="Discussion"/></div>}
  </div>;
}

function ChangeValue({ value, tone }) {
  if (value && typeof value === 'object') {
    const entries = Array.isArray(value) ? value.map((item, i) => [String(i + 1), item]) : Object.entries(value);
    return <dl className={`change-fields ${tone}`}>
      {entries.map(([key, item]) => <div key={key}>
        <dt className="mono">{key}</dt>
        {item && typeof item === 'object'
          ? <dd className="mono">{JSON.stringify(item)}</dd>
          : text(item) ? <dd>{text(item)}</dd> : <dd className="blank">—</dd>}
      </div>)}
    </dl>;
  }
  return <div className={`change-text ${tone}`}>{text(value)}</div>;
}

export function Change({ change }) {
  let { before, after } = change;
  if (before && after && [before, after].every(v => typeof v === 'object' && !Array.isArray(v))) {
    const changed = key => JSON.stringify(before[key]) !== JSON.stringify(after[key]);
    const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter(changed);
    const fields = obj => Object.fromEntries(keys.map(key => [key, obj[key]]));
    before = fields(before);
    after = fields(after);
  }
  const hasBefore = before != null && before !== '';
  const hasAfter = after != null && after !== '';
  const section = change.section || change.sheet || 'Record';
  const ident = change.id || change.uid;
  return <div className="change">
    <div className="change-head">
      <strong>{section}{change.record_label ? ` · ${change.record_label}` : ident ? ` · ${ident}` : ''}{change.field ? ` · ${change.field}` : ''}</strong>
      <span className="change-type mono">{CHANGE_TYPE[change.type] || text(change.type)}</span>
    </div>
    {(hasBefore || hasAfter) && <div className="change-body">
      {hasBefore && <>
        <span className="change-label"><MinusIcon size={12} className="tone-error" aria-hidden="true"/> Before</span>
        <ChangeValue value={before} tone="removed"/>
      </>}
      {hasAfter && <>
        <span className="change-label"><PlusIcon size={12} className="tone-success" aria-hidden="true"/> After</span>
        <ChangeValue value={after} tone="added"/>
      </>}
    </div>}
  </div>;
}

export function ChangesTab({ data, loading, compare, onCompare }) {
  const custom = compare && !compare.isDefault;
  const heading = custom ? 'Compare versions' : 'Changes from base';
  const note = custom
    ? [data?.from_label, data?.to_label].every(Boolean) ? `${data.from_label} → ${data.to_label}` : 'Version comparison'
    : data?.base_label ? `Compared with ${data.base_label}` : 'Working copy comparison';
  return <div className="changes-tab paper-column">
    <div className="section-head">
      <h2>{heading}</h2>
      <span className="head-count">{note}</span>
    </div>
    {compare?.options?.length > 1 && <div className="compare-controls" role="group" aria-label="Compare">
      <Field label="From"><Select value={compare.from} onChange={(_, value) => onCompare({ from: value.value, to: compare.to })}>
        {compare.options.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </Select></Field>
      <Field label="To"><Select value={compare.to} onChange={(_, value) => onCompare({ from: compare.from, to: value.value })}>
        {compare.options.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </Select></Field>
      {custom && <Button appearance="subtle" className="link-button" onClick={() => onCompare(null)}>Base against working copy</Button>}
    </div>}
    {custom && data?.same_instruction === false && <p className="section-note compare-note">These versions were made under different instructions, so some differences may come from the instruction rather than the extraction.</p>}
    {loading && <Loading label="Loading changes"/>}
    {!loading && !data?.changes?.length && <Empty>{custom ? 'No differences between these versions.' : 'No differences from this working copy’s base.'}</Empty>}
    {!loading && data?.changes?.length > 0 && <div className="change-list">
      {data.changes.map((change, index) => <Change key={index} change={change}/>)}
    </div>}
  </div>;
}

function RevisionDownloads({ slug, revision, compatible }) {
  const links = exportLinks(slug, `rev:${revision}`);
  return <>
    <Button as="a" appearance="subtle" className="link-button" icon={<DownloadSimpleIcon size={16}/>} href={links.json.href} title={links.json.title} download>JSON</Button>
    {compatible && <Button as="a" appearance="subtle" className="link-button" icon={<DownloadSimpleIcon size={16}/>} href={links.xlsx.href} title={links.xlsx.title} download>Excel</Button>}
  </>;
}

export function HistoryTab({ data, loading, editable, onRestore, lastSaved, focus, slug, onCompareRevision }) {
  useEffect(() => {
    if (!focus || !data) return;
    const frame = requestAnimationFrame(() => document.getElementById(`revision-${focus.revision}`)?.scrollIntoView({ block: 'start' }));
    return () => cancelAnimationFrame(frame);
  }, [focus?.nonce, data]);
  return <div className="history-tab paper-column">
    <div className="section-head">
      <h2>Revision history</h2>
      <span className="head-count">Restoring creates a new revision and preserves this record.</span>
    </div>
    {lastSaved && <p className="section-note">{lastSaved}</p>}
    {loading && <Loading label="Loading history"/>}
    {!loading && !data?.history?.length && <Empty>No saved revisions yet.</Empty>}
    {!loading && data?.history?.map(item => <article className={`history-item ${focus?.revision === item.revision ? 'focused' : ''}`} id={`revision-${item.revision}`} key={item.revision}>
      <div className="history-head">
        <div>
          <strong>Revision <span className="mono">{item.revision}</span></strong>
          {(item.at || item.actor) && <span className="mono">{[friendlyDate(item.at), item.actor].filter(Boolean).join(' · ')}</span>}
        </div>
        <div className="history-actions">
          {slug && <RevisionDownloads slug={slug} revision={item.revision} compatible={item.compatible}/>}
          {onCompareRevision && item.revision !== data.history[0]?.revision && <Button appearance="subtle" className="link-button" onClick={() => onCompareRevision(item.revision)}>Compare with working copy</Button>}
          {editable && item.compatible && <Button appearance="secondary" icon={<ArrowClockwiseIcon size={16}/>} onClick={() => onRestore(item.revision)}>Restore</Button>}
        </div>
      </div>
      <p>{item.reason || 'Saved edit'}</p>
      {item.summary && item.summary !== count(item.changes?.length || 0, 'change') && <div className="history-summary mono">{typeof item.summary === 'string' ? item.summary : JSON.stringify(item.summary)}</div>}
      {item.changes?.length > 0 && <details open={focus?.revision === item.revision || undefined}>
        <summary><CaretRightIcon size={16} className="caret" aria-hidden="true"/><span className="mono">{count(item.changes.length, 'change')}</span></summary>
        {item.changes.map((change, i) => <Change key={i} change={change}/>)}
      </details>}
    </article>)}
  </div>;
}
