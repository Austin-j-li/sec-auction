import { useEffect, useRef, useState } from 'react';
import { Button, Field, Select, Textarea } from '@fluentui/react-components';
import { ArrowUpIcon, CaretRightIcon } from '@phosphor-icons/react';
import { sendAsk, askConversation, count } from './api';
import { Change } from './Review';
import { shortTime } from './trace';
import { Message } from './ui';

const pending = turn => ['queued', 'running'].includes(turn.state);

function Passage({ cite, onQuote, reliable }) {
  const filing = cite.source === 'filing.txt';
  const source = filing ? (cite.page ? `${reliable ? '' : 'Approx. '}p. ${cite.page}` : `Passage ${cite.line}`)
    : cite.location || `${cite.source === 'guide.md' ? 'Guide' : 'Decisions'} · line ${cite.line}`;
  return <blockquote className="ask-passage">
    <span>{cite.quote}</span>
    {filing ? <Button appearance="subtle" className="link-button" onClick={() => onQuote({ text: cite.quote, page: cite.page, block: cite.line - 1 })}>View in filing · {source}</Button>
      : <cite>{source}</cite>}
  </blockquote>;
}

function Preview({ proposal }) {
  return <>
    {proposal.changes.map((change, i) => <Change key={i} change={change}/>)}
    {proposal.calculation_error ? <Message type="warning" title="Calculations unavailable" detail={proposal.calculation_error}/>
      : proposal.comparable === false ? <p className="fine-print">The saved ledger has no calculations to compare.</p>
      : proposal.effects.length ? <details className="mechanical-panel" open={proposal.effects.length <= 4 || undefined}>
      <summary><CaretRightIcon className="caret" size={16}/><strong>Calculated effects</strong>
        <span className="head-count">{count(proposal.effects.length, 'record')} affected</span></summary>
      {proposal.effects.map((change, i) => <Change key={i} change={change}/>)}
    </details> : <p className="fine-print">No change to the calculated fields shown here.</p>}
    {!!(proposal.remaining_errors || proposal.remaining_blocks) && <p className="tone-warning">
      After this edit, {count(proposal.remaining_errors, 'validation error')} and {count(proposal.remaining_blocks, 'other item')} to fix remain.
    </p>}
    {!!proposal.issues?.length && <ul className="tone-warning">
      {proposal.issues.map((issue, i) => <li key={i}>{issue.event_id || issue.path} · {issue.message}</li>)}
    </ul>}
    {!!proposal.warnings?.length && <details className="mechanical-panel" open>
      <summary><CaretRightIcon className="caret" size={16}/><strong>Warnings after this edit</strong>
        <span className="head-count">{proposal.warnings.length}</span></summary>
      <ul>{proposal.warnings.map((issue, i) => <li key={i}>{issue.event_id || issue.path} · {issue.message}</li>)}</ul>
    </details>}
  </>;
}

function DraftPreview({ deal, session, operations }) {
  const [draft, setDraft] = useState(null);
  const records = operations.filter(op => op.type !== 'review');
  const current = draft?.operations === operations ? draft : null;
  const { revision, base_sha256 } = deal.workspace;
  useEffect(() => {
    if (!records.length) return;
    let active = true;
    sendAsk(deal.slug, session, {
      action: 'preview', human: true, revision, base_sha256, derive_version: deal.derived?.derive_version, operations: records,
    }).then(proposal => { if (active) setDraft({ operations, proposal }); })
      .catch(err => { if (active) setDraft({ operations, error: err.message }); });
    return () => { active = false; };
  }, [operations, revision, base_sha256, deal.slug, deal.derived?.derive_version]);
  return <section className="paper-column ask-proposal">
    <header className="section-head"><h2>Unsaved edits</h2><span className="head-count">Based on revision {deal.workspace.revision}</span></header>
    <p className="section-note">Claude reads the saved ledger, not these edits. Their effects are calculated here without using your plan.</p>
    {!records.length ? <p>Review marks do not affect the calculations.</p>
      : current?.proposal ? <Preview proposal={current.proposal}/>
      : !current?.error && <p role="status">Calculating effects…</p>}
    {current?.error && <Message type="error" title={current.error}/>}
  </section>;
}

function Proposal({ turn, current, disabled, onSave, onEdit }) {
  const proposal = turn.result.proposal;
  const [reason, setReason] = useState(proposal.reason);
  const [savedRevision, setSaved] = useState(null);
  const saved = savedRevision ?? turn.result.accepted_revision;
  const { revision, base_sha256, derive_version } = turn.params;
  const revisionRequest = { proposal_id: turn.id, revision, base_sha256, derive_version, operations: proposal.operations,
    reason: `Ask Claude ${turn.id.slice(0, 8)} · ${reason.trim()}` };
  async function accept() {
    const result = await onSave(revisionRequest);
    if (result != null) setSaved(result);
  }
  return <section className="ask-proposal" aria-label="Proposed revision">
    <h3>Proposed revision</h3>
    <Preview proposal={proposal}/>
    {saved != null ? <p className="tone-success">Saved as revision {saved}. Review status stays separate.</p>
      : !current ? <p className="fine-print">The ledger or calculations changed. Ask again to update this proposal.</p>
      : <>
        <Field label="Reason for this revision" hint="Visible in the shared history">
          <Textarea rows={2} maxLength={900} value={reason} onChange={(_, d) => setReason(d.value)} disabled={disabled}/>
        </Field>
        <div className="ask-actions">
          <Button appearance="secondary" onClick={() => onEdit(revisionRequest)} disabled={disabled}>Edit proposal</Button>
          <Button appearance="primary" onClick={accept} disabled={disabled || !reason.trim()}>Accept and save revision</Button>
        </div>
        <p className="fine-print">Edit the proposed records in a draft or save them as shown. Review status stays separate.</p>
      </>}
  </section>;
}

function WorkbookEvidence({ workbook, eventId, onJumpEvent }) {
  if (!workbook?.rows?.length) return <p className="fine-print">{workbook?.notice}</p>;
  const rows = workbook.rows.filter(row => !eventId || row.event_ids.includes(eventId));
  if (!rows.length) return <p className="fine-print">No direct workbook match. Select the whole deal to check other rows.</p>;
  return <details className="ask-workbook" open={Boolean(eventId) && rows.length <= 3}>
    <summary>Alex’s workbook · {count(rows.length, 'candidate row')}</summary>
    <p className="fine-print">Check the bidder and date. A match can be uncertain. Red cells identify Alex’s edits to the Chicago data.</p>
    {rows.map(({ row, cells, comparison: c, event_ids: ids }) => <article key={row}>
      <strong>{[`deal_details!${row}`, cells.BidderName, c.alex_date].filter(Boolean).join(' · ')}</strong>
      <p>{[cells.bid_note, c.expected_exit_reason, cells.bid_type, cells.bid_value_pershare ?? [cells.bid_value_lower, cells.bid_value_upper].filter(v => v != null).join('–'),
        cells.additional_note].filter(v => v !== '' && v != null).join(' · ')}</p>
      {[cells.comments_1, cells.comments_2, cells.comments_3].filter(Boolean).map((note, i) => <p key={i}>{note}</p>)}
      {c.review_hint && <p className="tone-warning">{c.review_hint}
        {c.ledger_upfront != null && ` Ledger upfront price · ${c.ledger_upfront}`}</p>}
      <div className="fine-print">{c.provenance}{c.red_cells && ` · Red cells · ${c.red_cells}`}</div>
      <div>{ids.map(id => <button key={id} type="button" className="ask-event mono" onClick={() => onJumpEvent(id)}>{id}</button>)}
        {[c.ledger_event, c.ledger_exit_reason, c.status === 'agree' ? 'Event codes agree' :
          c.status === 'exit, other label or reason' ? 'Exit differs' : c.status,
          c.T1 && `T1 ${c.T1}`, c.agree_T1 === 'N' && 'Bid type differs',
          c.agree_all_cash === 'N' && 'Cash mix differs', c.per_share_match === 'differs' && 'Price differs',
          c.date_gap_days > 0 && `${c.date_gap_days} days apart`].filter(Boolean).join(' · ')}
      </div>
    </article>)}
  </details>;
}

function Answer({ turn, deal, onJumpEvent, onQuote, onSave, onEdit, disabled }) {
  const { params, result } = turn;
  const current = params.revision === deal.workspace.revision && params.base_sha256 === deal.workspace.base_sha256
    && params.derive_version === deal.derived?.derive_version;
  const jump = id => current && deal.doc.events.some(e => e.id === id);
  return <article className="ask-turn">
    <div className="comment-meta">
      <strong className="comment-author">You</strong>
      <span>· {params.event_id || 'Whole deal'} · Revision {params.revision} · {shortTime(turn.created_at)}</span>
    </div>
    <p className="ask-question">{params.question}</p>
    {turn.state === 'cancelled' && <span className="fine-print">Cancelled</span>}
    {turn.error && <p className="tone-error">{turn.error}</p>}
    {result && <>
      <strong className="ask-name">{params.engine_label}</strong>
      <p className="ask-answer">{result.answer.split(/(\be[1-9]\d*\b)/g).map((part, i) => jump(part)
        ? <button type="button" className="ask-event mono" key={i} onClick={() => onJumpEvent(part)}>{part}</button>
        : part)}</p>
      {result.evidence.map((cite, i) => <Passage key={i} cite={cite} onQuote={onQuote} reliable={deal.pages_reliable}/>)}
      {result.warning && <Message type="warning" title={result.warning}/>}
      {result.proposal && <Proposal turn={turn} current={current} onSave={onSave} onEdit={onEdit} disabled={disabled}/>}
    </>}
  </article>;
}

export default function Ask({ active, deal, selectedId, session, editable, operations, onSave, onEdit, onJumpEvent, onQuote, onSettings, onWorking, onReload }) {
  const { slug, workspace } = deal;
  const dirty = operations.length > 0;
  const [chat, setChat] = useState(null);
  const [question, setQuestion] = useState('');
  const [eventScope, setEventScope] = useState(true);
  const [busy, setBusy] = useState(false);
  const [sendError, setSendError] = useState(null);
  const [pollError, setPollError] = useState(null);
  const error = sendError || pollError;
  const [retry, setRetry] = useState(0);
  const latest = useRef(null);
  const turns = chat?.turns || [];
  const waiting = turns.find(pending);
  const last = turns.at(-1);
  const working = workspace?.selected_version === 'working';

  useEffect(() => {
    if (!active || !working || deal.compatible === false || !session.can_edit || busy) return;
    let alive = true, timer;
    async function refresh() {
      try {
        const data = await askConversation(slug);
        if (!alive) return;
        setChat(data); setPollError(null);
        if (data.turns.some(pending)) timer = setTimeout(refresh, 2500);
      } catch (err) { if (alive) setPollError(err); }
    }
    refresh();
    return () => { alive = false; clearTimeout(timer); };
  }, [active, slug, session.can_edit, working, busy, retry, deal.compatible]);

  useEffect(() => {
    if (active && !dirty) latest.current?.scrollIntoView({ block: 'start' });
  }, [active, dirty, last?.id, last?.state]);

  if (!active) return null;
  if (deal.compatible === false) return <Message title="Select a current ledger to use Ask Claude."/>;
  if (!session.can_edit) return <Message title="Sign in to use Ask Claude."/>;
  if (!working) return <Message title="Ask Claude uses the saved working copy.">
    <Button appearance="subtle" className="link-button" onClick={onWorking}>Open working copy</Button>
  </Message>;
  const selected = deal.doc?.events?.find(e => e.id === selectedId);
  const event = eventScope ? selected : null;
  const source = deal.event_quotes?.[event?.id];
  const party = deal.doc?.parties?.find(p => p.id === event?.party_id)?.name;
  const eventLabel = selected && [selected.id, deal.choices?.event_type_labels?.[selected.event_type] || selected.event_type, selected.date || selected.when].filter(Boolean).join(' · ');
  const suggestions = event ? [
    'How did Alex code this event? Show the row and explain any difference.',
    event.event_type === 'bid' ? 'How do the terms of this offer affect bidder commitment?' : 'What does the filing establish about this event?',
    'Trace the live bidder count here. Does anyone enter or exit twice?',
    'Check this record against the filing. Propose a correction if the evidence supports one.',
  ] : [
    'Which workbook differences could change the estimates? Show the evidence.',
    'Which judgments could change the competition history or the eligibility of this deal?',
    'Reconcile the bidders admitted, the offers received and the exits in each round.',
  ];
  const disabled = !editable || dirty || deal.hidden || busy || Boolean(waiting);
  const canSend = chat?.connected && !disabled && question.trim();
  async function send(cancel = false) {
    if (busy || (!cancel && !canSend)) return;
    setBusy(true); setSendError(null); setPollError(null);
    try {
      const data = await sendAsk(slug, session, cancel ? { action: 'cancel', job_id: waiting.id } : {
        action: 'ask', revision: workspace.revision, base_sha256: workspace.base_sha256, derive_version: deal.derived?.derive_version,
        question, event_id: event?.id || null,
      });
      setChat(data);
      if (!cancel) setQuestion('');
    } catch (err) { setSendError(err); }
    finally { setBusy(false); }
  }
  const progress = waiting && <div className="ask-actions">
    <span role="status">{waiting.cancel_requested ? 'Cancellation requested' : waiting.state === 'queued' ? 'Question queued' : 'Claude is reading the evidence…'}</span>
    <Button appearance="secondary" disabled={busy || waiting.cancel_requested} onClick={() => send(true)}>Cancel</Button>
  </div>;
  return <div className="ask-view">
    <div className="ask-thread paper-column">
      {dirty && <DraftPreview deal={deal} session={session} operations={operations}/>}
      <header className="section-head">
        <h2>Ask Claude</h2>
        <span className="head-count">Revision {workspace.revision}{chat?.model && ` · ${chat.model}`}</span>
      </header>
      <p className="section-note">Claude compares this filing, the saved ledger and the calculations with Alex’s sources and the current decisions. Only you can accept a proposal.</p>
      {!dirty && <WorkbookEvidence key={event?.id || 'deal'} workbook={deal.workbook} eventId={event?.id} onJumpEvent={onJumpEvent}/>}
      {turns.map(turn => <div key={turn.id} ref={turn.id === last?.id ? latest : null}>
        <Answer turn={turn} deal={deal} onJumpEvent={onJumpEvent} onQuote={onQuote} onSave={onSave} onEdit={onEdit} disabled={disabled}/>
      </div>)}
      {progress}
      {!dirty && !turns.length && <>
        {event && <section className="ask-context">
          <strong>{[eventLabel, party].filter(Boolean).join(' · ')}</strong>
          {event.quote && (source?.located
            ? <Passage cite={{ source: 'filing.txt', quote: event.quote, page: source.found_page || event.page, line: source.start.block + 1 }}
              onQuote={onQuote} reliable={deal.pages_reliable}/>
            : <p className="tone-warning">The recorded quote did not match the filing. Check the original text before you edit this event.</p>)}
        </section>}
        <div className="ask-suggestions">
          {suggestions.map(suggestion => <Button appearance="subtle" className="link-button" key={suggestion} onClick={() => setQuestion(suggestion)}>{suggestion}</Button>)}
        </div>
      </>}
      {error && <Message type="error" title={error.message}>
        <Button appearance="subtle" className="link-button" onClick={() => { setSendError(null); setPollError(null); setRetry(v => v + 1); }}>Refresh conversation</Button>
        {error.status === 409 && <Button appearance="subtle" className="link-button" onClick={onReload}>Reload deal</Button>}
      </Message>}
    </div>
    {!dirty && <form className="ask-form" onSubmit={e => { e.preventDefault(); send(); }}>
      {deal.hidden ? <p className="tone-warning">Unhide the deal to ask a question.</p>
        : chat && !chat.connected && <p>Connect your Claude account to ask a question.
          <Button appearance="subtle" className="link-button" onClick={onSettings} type="button">Open Settings</Button>
        </p>}
      <label className="ask-scope">About
        <Select aria-label="Question scope" value={event ? 'event' : 'deal'} onChange={(_, d) => setEventScope(d.value === 'event')}>
          {selected && <option value="event">{eventLabel}</option>}
          <option value="deal">Whole deal</option>
        </Select>
      </label>
      <Textarea aria-label="Question for Claude" value={question} maxLength={4000} rows={3}
        placeholder={turns.length ? 'Ask a follow-up…' : 'Ask about the evidence or propose a different reading…'}
        onChange={(_, d) => setQuestion(d.value)} disabled={busy}
        onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); send(); } }}/>
      <div className="ask-actions">
        <span className="fine-print">Each question uses your Claude plan. Follow-ups include your last five answers on this version of the ledger.</span>
        <Button appearance="primary" type="submit" disabled={!canSend} icon={<ArrowUpIcon size={15}/>}>Ask Claude</Button>
      </div>
    </form>}
  </div>;
}
