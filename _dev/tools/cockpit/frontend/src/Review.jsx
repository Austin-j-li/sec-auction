import { useEffect } from 'react';
import { Button, Field, Select } from '@fluentui/react-components';
import { ArrowClockwiseIcon, CaretRightIcon, DownloadSimpleIcon, MinusIcon, PlusIcon, XCircleIcon } from '@phosphor-icons/react';
import Comments from './Comments';
import { count, exportLinks, text } from './api';
import { Dot, Empty, friendlyDate, Loading, SeverityGlyph } from './ui';
import { importCheckText, liveCheckText } from './runs';

function labelStatus(value) { return text(value).replaceAll('_', ' '); }

const VERDICT_TONE = { pass: 'success', pass_with_warnings: 'warning', fail: 'error', error: 'error' };
const CHANGE_TYPE = { update: 'Update', insert: 'Insert', delete: 'Delete', move: 'Move', decision: 'Review mark' };
const EDITORIAL_WARNING_CODES = new Set(['note.word_count', 'exclusivity.duplicate_request']);
const FLAG_TITLES = {
  'deadline.verbal_unclosed': 'Unclosed verbal deadline',
  'commitment.financing_evidence': 'Financing hurdle carried forward',
  'commitment.diligence_period': 'Two-week diligence hurdle carried forward',
  'exit.superseded_by_earlier_trigger': 'Earlier exit anchor replaced later exit',
  'exit.target_without_bid': 'Seller cut with no recorded bid',
  'scope.partial_only_unclosed': 'Uncertain whole-company vs. partial scope',
  'participation.open_at_end': 'Process ends with open bidder count',
  'auction.undetermined': 'Uncertain second entrant (auction screen)',
};

function plainFlagTitle(code) {
  const raw = text(code);
  if (FLAG_TITLES[raw]) return FLAG_TITLES[raw];
  const tail = raw.includes('.') ? raw.split('.').slice(1).join(' ') : raw;
  const spaced = tail.replaceAll('_', ' ').trim();
  return spaced ? spaced[0].toUpperCase() + spaced.slice(1) : 'Review flag';
}

function fmtPrice(bid) {
  const lo = bid.price_low;
  const hi = bid.price_high;
  const fmt = v => (Number.isInteger(v) ? String(v) : Number(v).toFixed(2).replace(/\.?0+$/, ''));
  if (lo != null && hi != null) return lo === hi ? `USD ${fmt(lo)}` : `USD ${fmt(lo)}–${fmt(hi)}`;
  if (lo != null) return `>= USD ${fmt(lo)}`;
  if (hi != null) return `<= USD ${fmt(hi)}`;
  return bid.unpriced_basis ? labelStatus(bid.unpriced_basis) : 'Unpriced';
}

function fmtBounds(lo, hi) {
  if (lo == null && hi == null) return '—';
  if (lo != null && hi != null) return lo === hi ? String(lo) : `${lo}–${hi}`;
  return lo != null ? `${lo}+` : `<= ${hi}`;
}

function HardBlocksPanel({ deal, onJumpEvent }) {
  const blockFlags = (deal.derived?.audit_flags || []).filter(flag => text(flag.code).startsWith('block.'));
  const deriveError = deal.derived?.error;
  const mechErrors = deal.validation?.mechanical_errors || [];
  if (!deal.blocked && !blockFlags.length && !deriveError && !mechErrors.length) return null;
  return <section className="hard-blocks-panel" role="alert" aria-label="Hard blocks">
    <div className="hard-blocks-head">
      <XCircleIcon size={18} className="tone-error" aria-hidden="true"/>
      <h3>Hard blocks — excluded from estimation store</h3>
      <span className="mono tone-error">{count(blockFlags.length + (deriveError ? 1 : 0) + mechErrors.length, 'blocker')}</span>
    </div>
    <p className="fine-print">{deal.compatible === false ? 'This version uses a historical schema. Its JSON remains available.' : 'Resolve the errors below before sign-off.'}</p>
    {deriveError && <div className="hard-block-error mono">DeriveError: {deriveError}</div>}
    {blockFlags.length > 0 && <ul className="flag-list">
      {blockFlags.map((flag, idx) => <li key={flag.flag_id || idx}>
        <strong className="tone-error">{plainFlagTitle(flag.code)}</strong>
        {flag.event_id && onJumpEvent && <Button appearance="subtle" className="link-button mono" onClick={() => onJumpEvent(flag.event_id)}>{flag.event_id}</Button>}
        <span className="flag-detail">{[flag.who, flag.message].filter(Boolean).join(' · ')}</span>
      </li>)}
    </ul>}
  </section>;
}

function DecisionsRequiredPanel({ deal, onJumpEvent, onOpenTab }) {
  const questions = deal.doc?.questions || [];
  const allFlags = (deal.derived?.audit_flags || []).filter(flag => !text(flag.code).startsWith('block.'));
  const decisionFlags = allFlags.filter(flag => flag.priority === 'high' || flag.priority === 'medium');
  const eventsById = new Set((deal.doc?.events || []).map(ev => ev.id));
  const total = questions.length + decisionFlags.length;

  return <section className="review-tier review-decisions" aria-label="Decisions required">
    <div className="review-tier-head">
      <div>
        <h3>1. Decisions required</h3>
        <p className="fine-print">Only items where a dataset number depends on judgment — filing questions and outcome-changing alerts.</p>
      </div>
      <span className="mono tone-muted">{total ? count(total, 'item') : 'Clear'}</span>
    </div>
    {!total && <p className="review-clear-line"><Dot tone="success"/> No open judgment calls or outcome-changing alerts on this record.</p>}
    {questions.length > 0 && <div className="decision-group">
      <div className="decision-group-head">
        <h4 className="block-label">Filing questions ({questions.length})</h4>
        {onOpenTab && <Button appearance="subtle" className="link-button" onClick={() => onOpenTab('questions')}>Edit in Questions tab</Button>}
      </div>
      <ul className="decision-list">
        {questions.map(q => <li key={q.id} className="decision-card">
          <div className="decision-card-head">
            <strong>{q.question}</strong>
            <span className="mono tone-muted">{q.kind === 'process' ? 'Process' : 'Substantive'}{q.pages?.length ? ` · p. ${q.pages.join(', ')}` : ''}</span>
          </div>
          {q.recommended_answer && <p className="decision-rec"><strong>Recommended:</strong> {q.recommended_answer}</p>}
          {q.rationale && <p className="fine-print">{q.rationale}</p>}
          {q.impact && <p className="fine-print"><strong>Impact:</strong> {q.impact}</p>}
          {q.event_ids?.length > 0 && <div className="decision-jumps">
            {q.event_ids.map(id => eventsById.has(id) && onJumpEvent
              ? <Button key={id} appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(id)}>{id}</Button>
              : <span key={id} className="mono tone-muted">{id}</span>)}
          </div>}
        </li>)}
      </ul>
    </div>}
    {decisionFlags.length > 0 && <div className="decision-group">
      <h4 className="block-label">Outcome-changing alerts ({decisionFlags.length})</h4>
      <ul className="flag-list">
        {decisionFlags.map((flag, idx) => {
          const reviewed = flag.event_id && deal.row_review?.[flag.event_id]?.status === 'reviewed';
          return <li key={flag.flag_id || idx} className="decision-flag-row">
            <span className={`decision-pill ${flag.priority === 'high' ? 'tone-warning' : ''}`}>{plainFlagTitle(flag.code)}</span>
            {flag.event_id && eventsById.has(flag.event_id) && onJumpEvent
              ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(flag.event_id)}>{reviewed ? `✓ ${flag.event_id}` : flag.event_id}</Button>
              : flag.event_id && <span className="flag-location mono">{flag.event_id}</span>}
            <span className="flag-detail">{[flag.who, flag.message].filter(Boolean).join(' · ')}</span>
          </li>;
        })}
      </ul>
    </div>}
  </section>;
}

function EconomicSignOffPanel({ deal, onJumpEvent }) {
  const derived = deal.derived || {};
  const dealRow = derived.deal;
  const processes = derived.processes || [];
  const parties = derived.parties || [];
  const bids = derived.bids || [];
  const participation = derived.participation || [];
  const rounds = derived.rounds || [];
  const eventsById = new Set((deal.doc?.events || []).map(ev => ev.id));
  if (!dealRow && !parties.length && !bids.length) return null;

  const jump = (id, label) => (id && eventsById.has(id) && onJumpEvent
    ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(id)}>{label || id}</Button>
    : <span className="mono tone-muted">{label || id || '—'}</span>);

  let winners = 0;
  let reportedWithdrawals = 0;
  let silentDropouts = 0;
  let sellerCuts = 0;
  let postEntrants = 0;
  const partyEntry = new Map();
  const partyExit = new Map();
  for (const row of participation) {
    const isPost = row.round === 'post';
    const qty = row.count_point ?? row.count_lo ?? 1;
    if (row.change?.startsWith('entry') || row.change === 're-entry') {
      if (isPost) postEntrants += qty;
      if (!partyEntry.has(row.party_id)) partyEntry.set(row.party_id, row);
    }
    if (row.event_type === 'merger_agreement_signed' && !isPost) {
      winners += 1;
      partyExit.set(row.party_id, { label: 'Winner (signed)', date: row.date_from || row.when, id: row.source_event_id || row.event_id, tone: 'success' });
    } else if (row.exit_actor && !isPost) {
      const isInferred = Boolean(row.exit_inferred || row.inferred);
      if (row.exit_actor === 'target') {
        sellerCuts += qty;
        partyExit.set(row.party_id, { label: isInferred ? 'Seller cut (inferred)' : 'Seller cut', date: row.date_from || row.when, id: row.source_event_id || row.event_id, tone: '' });
      } else if (isInferred) {
        silentDropouts += qty;
        partyExit.set(row.party_id, { label: 'Silent dropout', date: row.date_from || row.when, id: row.source_event_id || row.event_id, tone: '' });
      } else {
        reportedWithdrawals += qty;
        partyExit.set(row.party_id, { label: 'Reported withdrawal', date: row.date_from || row.when, id: row.source_event_id || row.event_id, tone: '' });
      }
    }
  }

  const bidsByParty = new Map();
  for (const b of bids) {
    if (!bidsByParty.has(b.party_id)) bidsByParty.set(b.party_id, []);
    bidsByParty.get(b.party_id).push(b);
  }
  const competitors = parties.filter(p => p.role !== 'activist' && (p.entered_processes || p.whole_bid_count > 0 || partyExit.has(p.party_id)));
  const formalSequence = bids.filter(b => b.T1 === 'Formal' || b.T1_alone === 'Formal' || b.event_type === 'merger_agreement_signed');

  return <section className="review-tier review-signoff" aria-label="Economic sign-off summary">
    <div className="review-tier-head">
      <div>
        <h3>2. Economic sign-off summary</h3>
        <p className="fine-print">Competitor balance, formal price sequence, and round spine that feed the estimation tables.</p>
      </div>
      {dealRow?.auction_status && <span className="mono">{dealRow.auction_screen || `Auction: ${dealRow.auction_status}`}</span>}
    </div>

    <div className="signoff-metrics">
      {processes.map(proc => <div key={proc.process_id} className="signoff-chip">
        <span className="fine-print">Process {proc.process} ({proc.process_outcome || 'open'})</span>
        <strong>{proc.auction_screen || `${fmtBounds(proc.auction_count_lo, proc.auction_count_hi)} entrants`}</strong>
        <span className="fine-print">{[proc.initiation_excel, proc.merger_signed && `Signed ${proc.merger_signed}`, proc.agreed_upfront_price != null && `USD ${proc.agreed_upfront_price}`].filter(Boolean).join(' · ')}</span>
      </div>)}
      <div className="signoff-chip">
        <span className="fine-print">Pre-signing exit balance</span>
        <strong>{winners} won · {reportedWithdrawals} withdrew · {silentDropouts} silent · {sellerCuts} seller cut</strong>
        {postEntrants > 0 && <span className="fine-print">Post-signing go-shop entrants: {postEntrants}</span>}
      </div>
    </div>

    {competitors.length > 0 && <div className="signoff-block">
      <h4 className="block-label">Competitors ({competitors.length})</h4>
      <div className="signoff-table-wrap">
        <table className="signoff-table">
          <thead>
            <tr>
              <th>Competitor</th>
              <th>Type</th>
              <th>Entry</th>
              <th>Peak offer &amp; standing</th>
              <th>Outcome</th>
            </tr>
          </thead>
          <tbody>
            {competitors.map(p => {
              const pBids = bidsByParty.get(p.party_id) || [];
              const peak = pBids.reduce((best, cur) => {
                if (!best) return cur;
                const bVal = best.price_high ?? best.price_low ?? -1;
                const cVal = cur.price_high ?? cur.price_low ?? -1;
                return cVal >= bVal ? cur : best;
              }, null);
              const ent = partyEntry.get(p.party_id);
              const out = partyExit.get(p.party_id);
              return <tr key={p.party_id}>
                <td><strong>{p.name}</strong>{p.role === 'cohort' ? ' (group)' : ''}{p.is_acquirer ? ' · Buyer' : ''}</td>
                <td className="fine-print">{p.bidder_type_excel || 'Unknown'}</td>
                <td>{ent ? <>{jump(ent.source_event_id || ent.event_id, ent.date_from || ent.when || ent.event_id)} <span className="fine-print">{ent.event}</span></> : '—'}</td>
                <td>{peak ? <>{jump(peak.event_id, fmtPrice(peak))} <span className="fine-print">{peak.T1}{peak.T1 !== peak.T1_alone ? ' (downgraded by hurdle)' : ''}</span></> : <span className="fine-print">No bid</span>}</td>
                <td>{out ? <><span className={out.tone ? `tone-${out.tone}` : ''}>{out.label}</span> {jump(out.id, out.date || out.id)}</> : <span className="fine-print">Open / absorbed</span>}</td>
              </tr>;
            })}
          </tbody>
        </table>
      </div>
    </div>}

    {formalSequence.length > 0 && <div className="signoff-block">
      <h4 className="block-label">Formal &amp; final-stage price sequence ({formalSequence.length})</h4>
      <div className="signoff-table-wrap">
        <table className="signoff-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Competitor</th>
              <th>Round</th>
              <th>Price</th>
              <th>Standing</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {formalSequence.map(b => <tr key={b.event_id}>
              <td className="mono">{b.date_from || b.sort_date || '—'}</td>
              <td>{b.who}</td>
              <td className="mono">{b.round === 'pre' || b.round === 'post' ? b.round : `R${b.round}`}</td>
              <td className="mono">{fmtPrice(b)}</td>
              <td>{b.T1}{b.T1 !== b.T1_alone ? <span className="fine-print tone-warning"> (informal on carried hurdle)</span> : b.conditions && b.conditions !== 'None' ? <span className="fine-print"> · {b.conditions}</span> : ''}</td>
              <td>{jump(b.event_id, b.event_id)}</td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </div>}

    {rounds.length > 0 && <div className="signoff-block">
      <h4 className="block-label">Rounds &amp; deadlines ({rounds.length})</h4>
      <div className="signoff-table-wrap">
        <table className="signoff-table">
          <thead>
            <tr>
              <th>Round</th>
              <th>Opened</th>
              <th>Stage</th>
              <th>Admitted</th>
              <th>Due date</th>
              <th>Respondents</th>
              <th>Outcome</th>
            </tr>
          </thead>
          <tbody>
            {rounds.map(r => <tr key={r.round_id}>
              <td className="mono">P{r.process} R{r.round}</td>
              <td className="mono">{r.opened || '—'}</td>
              <td>{r.finality || '—'}</td>
              <td className="mono">{fmtBounds(r.admitted_lo, r.admitted_hi)}</td>
              <td className="mono">{r.due_dates || 'None'}</td>
              <td className="mono">{fmtBounds(r.bidders_bid_lo, r.bidders_bid_hi)}</td>
              <td>{r.deadline_outcome || '—'}</td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </div>}
  </section>;
}

function HousekeepingPanel({ deal, onJumpEvent }) {
  const validation = deal.validation || {};
  const check = deal.check || {};
  const errors = validation.mechanical_errors || [];
  const allWarnings = validation.semantic_warnings || [];
  const substantiveWarnings = allWarnings.filter(w => !EDITORIAL_WARNING_CODES.has(w.code));
  const editorialWarnings = allWarnings.filter(w => EDITORIAL_WARNING_CODES.has(w.code));
  const lowFlags = (deal.derived?.audit_flags || []).filter(flag => !text(flag.code).startsWith('block.') && flag.priority !== 'high' && flag.priority !== 'medium');
  const quoteStats = validation.quote_stats || {};
  const status = validation.status || check.status || 'not checked';
  const selected = deal.workspace?.selected_version;
  const original = selected && selected !== 'working' ? deal.versions?.find(version => version.id === selected) : null;
  const eventsById = new Set((deal.doc?.events || []).map(ev => ev.id));

  function issueList(issues, severity, label) {
    if (!issues.length) return null;
    return <>
      <h4 className={severity === 'error' ? 'block-label tone-error' : 'block-label'}>{label} ({issues.length})</h4>
      <ul className="issue-list">
        {issues.map((issue, i) => <li key={i} className={`issue ${severity}`}>
          <SeverityGlyph severity={severity} size={16}/>
          <code className="issue-code">
            {issue.event_id && eventsById.has(issue.event_id) && onJumpEvent
              ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(issue.event_id)}>{issue.event_id}</Button>
              : issue.path && <span className="issue-location">{issue.path} · </span>}
            {issue.code}
          </code>
          <span className="issue-message">{issue.message}</span>
        </li>)}
      </ul>
    </>;
  }

  return <details className="mechanical-panel" open={errors.length > 0 || undefined}>
    <summary title={liveCheckText(check)}>
      <CaretRightIcon size={16} className="caret" aria-hidden="true"/>
      <span className="summary-title">3. Editorial &amp; routine log</span>
      <span className="summary-meta mono">
        <span className={errors.length > 0 ? 'tone-error' : ''}>{count(errors.length, 'error')}</span>
        {substantiveWarnings.length > 0 && ` · ${count(substantiveWarnings.length, 'check')}`}
        {editorialWarnings.length > 0 && ` · ${count(editorialWarnings.length, 'editorial note')}`}
        {lowFlags.length > 0 && ` · ${count(lowFlags.length, 'auto-exit note')}`}
        {quoteStats.checked && <> · {quoteStats.matched}/{quoteStats.total_events} quotes matched</>}
        {' · '}
        <span className={`verdict tone-${VERDICT_TONE[status] || 'muted'}`}><Dot tone={VERDICT_TONE[status] || 'muted'}/> {labelStatus(status)}</span>
      </span>
    </summary>
    <div className="mechanical-content">
      <p className="checker-lines mono">{liveCheckText(check)}{original && <><br/>{importCheckText(original.checker)}</>}</p>
      {quoteStats.checked && <p className="fine-print mono">Verbatim quotes: {quoteStats.matched} matched, {quoteStats.unmatched} unmatched out of {quoteStats.total_events}.</p>}
      {issueList(errors, 'error', 'Mechanical errors')}
      {issueList(substantiveWarnings, 'warning', 'Other validation checks')}
      {issueList(editorialWarnings, 'warning', 'Editorial reminders (note length & duplicate requests)')}
      {lowFlags.length > 0 && <>
        <h4 className="block-label">Routine inferred-exit log ({lowFlags.length})</h4>
        <ul className="flag-list">
          {lowFlags.map((flag, i) => <li key={flag.flag_id || i}>
            <code className="issue-code">{flag.code}</code>
            {flag.event_id && eventsById.has(flag.event_id) && onJumpEvent
              ? <Button appearance="subtle" className="link-button mono inline-jump" onClick={() => onJumpEvent(flag.event_id)}>{flag.event_id}</Button>
              : flag.event_id && <span className="flag-location mono">{flag.event_id}</span>}
            <span className="flag-detail">{[flag.who, flag.message].filter(Boolean).join(' · ')}</span>
          </li>)}
        </ul>
      </>}
      {!errors.length && !allWarnings.length && !lowFlags.length && <p>No editorial reminders or routine log entries.</p>}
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
  const uniqueIds = new Set([...groups.values()].flatMap(set => [...set]));
  return <details className="mechanical-panel">
    <summary>
      <CaretRightIcon size={16} className="caret" aria-hidden="true"/>
      <span className="summary-title">Deep-reading checklist (optional line-by-line guide)</span>
      <span className="summary-meta mono">{count(groups.size, 'category', 'categories')} · {count(uniqueIds.size, 'event')}</span>
    </summary>
    <div className="mechanical-content review-priorities-body">
      <p className="fine-print">Optional full-ledger audit checklist covering stage boundaries, deadlines, bidder types, exits, bid commitment, and workbook differences.</p>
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
    </div>
  </details>;
}
const BID_REVIEW = new Set(['bid', 'other_scope_bid']);

export function ReviewTab({ deal, onJumpEvent, onOpenTab, trace }) {
  return <div className="review-tab paper-column">
    <div className="section-head">
      <h2>Review</h2>
    </div>
    <HardBlocksPanel deal={deal} onJumpEvent={onJumpEvent}/>
    <DecisionsRequiredPanel deal={deal} onJumpEvent={onJumpEvent} onOpenTab={onOpenTab}/>
    <EconomicSignOffPanel deal={deal} onJumpEvent={onJumpEvent}/>
    <ReviewPriorities deal={deal} onJumpEvent={onJumpEvent} onOpenTab={onOpenTab}/>
    <HousekeepingPanel deal={deal} onJumpEvent={onJumpEvent}/>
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
