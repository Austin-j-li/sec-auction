import { useEffect, useState } from 'react';
import { Button, Checkbox, Field, Input, Select } from '@fluentui/react-components';
import { StopIcon, WarningIcon } from '@phosphor-icons/react';
import { count, exportLinks, plainClick } from './api';
import { defaultInstructionId, instructionOptionLabel, orderInstructions } from './instructions';
import {
  accountLabel, activeRunLabel, CANCELLABLE_STATES, checkerLabel, connectHint, DEFAULT_TIMEOUT,
  effortFor, extractNotice, failureText, formatElapsed, GROUP_LABELS, isActive, jobElapsed,
  jobEngineLabel, jobInstructionLabel, pickEngine, planUsageText, runSummary, STATE_LABELS,
  stateTone, TIMEOUT_RANGE, usageText, validTimeout,
} from './runs';
import { displayName, shortTime } from './trace';
import { Dot, Empty, Loading, Message, Modal } from './ui';

function useTick(active) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

export function RunBadge({ jobs, onOpen }) {
  const label = activeRunLabel(jobs, useTick(Boolean((jobs || []).some(isActive))));
  return label ? <button type="button" className="run-badge" onClick={onOpen} title="Open the Runs tab"><Dot tone="warning"/><span className="mono">{label}</span></button> : null;
}

export function RunsTab({
  jobs, error, loading, canCancel, onCancel, onOpenVersion, deal,
  hiddenCount = 0, showHidden, onShowHidden,
}) {
  const now = useTick((jobs || []).some(isActive));
  const known = new Set((deal.versions || []).map(v => v.id));
  const archive = deal.workbooks || [];
  const books = archive.filter(b => !b.hidden || showHidden);
  const hidden = hiddenCount + archive.filter(b => b.hidden).length;

  return <div className="runs-tab paper-column">
    {books.length > 0 && <details className="workbook-archive" open={deal.pending}>
      <summary>{count(books.length, 'archived workbook')}</summary>
      {books.map(book => <div key={book.id}>
        <a href={exportLinks(deal.slug, book.id).xlsx.href} download>{book.label || book.id} · {shortTime(book.started_at)} · Excel</a>
        {book.revisions.map(n => <a key={n} href={exportLinks(deal.slug, `archive:${n}`).json.href} download>Revision {n} · Saved sheets and review notes · JSON</a>)}
      </div>)}
    </details>}
    <div className="section-head"><h2>Extraction runs</h2><span className="head-count mono">{jobs ? count(jobs.length, 'run') : ''}</span></div>
    <p className="section-note">The model gets only the instruction, JSON schema, and this deal’s filing. It can repair mechanical errors once. A successful run creates a read-only original. You decide whether to use it as the base for an existing working copy.</p>
    {hidden > 0 && <Checkbox className="hidden-toggle" label={`Show hidden versions (${hidden})`} checked={showHidden} onChange={(_, d) => onShowHidden(Boolean(d.checked))}/>}
    {error && <Message type="error" title="Runs could not be loaded." detail={error}/>}
    {loading && !jobs && <Loading label="Loading runs"/>}
    {jobs && !jobs.length && !error && !archive.length && <Empty>No extraction runs for this deal yet.</Empty>}
    {jobs?.map(job => {
      const failure = ['failed', 'timed_out', 'cancelled'].includes(job.state) ? failureText(job) : null;
      const res = job.result || {};
      const chk = res.checker;
      const elapsed = formatElapsed(jobElapsed(job, now));
      const repaired = Boolean(chk?.repaired || job.params?.repaired);
      const chkParts = chk ? [
        checkerLabel(chk),
        count(chk.errors ?? 0, 'error'),
        count(chk.warnings ?? 0, 'warning'),
        chk.block_flags && count(chk.block_flags, 'hard block'),
        chk.high_flags && count(chk.high_flags, 'high flag'),
      ].filter(Boolean).join(' · ') : '';
      const meta = [elapsed && (isActive(job) ? `${elapsed} so far` : elapsed), usageText(res.usage), chkParts].filter(Boolean);
      return <article className="run-item" key={job.id} data-state={job.state}>
        <div className="run-head">
          <div>
            <strong>
              <Dot tone={stateTone(job.state)}/>{STATE_LABELS[job.state] || job.state}{job.cancel_requested && isActive(job) ? ' · cancelling' : ''}
              {repaired && <span className="status-badge badge-repaired mono" title={chk?.pass1_errors != null ? `Pass 1 had ${count(chk.pass1_errors, 'mechanical error')}` : undefined}>Auto-repaired</span>}
              {chk?.block_flags > 0 && <span className="status-badge badge-block mono">{count(chk.block_flags, 'hard block')}</span>}
            </strong>
            <span className="mono">{[`${jobEngineLabel(job)} · ${job.params?.effort || '—'}`, jobInstructionLabel(job), displayName(job.actor), shortTime(job.created_at)].join(' · ')}</span>
          </div>
          <span className="run-actions">
            {job.state === 'completed' && job.version_id && known.has(job.version_id) && <Button appearance="subtle" className="link-button" onClick={() => onOpenVersion(job.version_id)}>Open version</Button>}
            {canCancel && CANCELLABLE_STATES.has(job.state) && !job.cancel_requested && <Button appearance="secondary" icon={<StopIcon size={16}/>} onClick={() => onCancel(job)}>Cancel</Button>}
          </span>
        </div>
        {meta.length > 0 && <p className="run-meta mono">{meta.join(' · ')}</p>}
        {failure && <p className={`run-failure ${job.state === 'cancelled' ? '' : 'tone-error'}`}>{failure}</p>}
        {job.error && job.state !== 'completed' && <p className="run-error mono">{job.error}</p>}
      </article>;
    })}
  </div>;
}

export function ExtractDialog({
  user, account, accountError, instructions, instructionsError, busy, error,
  onStart, onClose, onSettings, dialogRef, working = null,
}) {
  const engines = account?.engines || [];
  const [engineId, setEngineId] = useState(null);
  const [effort, setEffort] = useState(null);
  const [fast, setFast] = useState(false);
  const [instructionId, setInstructionId] = useState(null);
  const [timeout, setTimeoutMinutes] = useState(String(DEFAULT_TIMEOUT));
  const engine = pickEngine(engines, engineId, account?.default_engine);
  const items = orderInstructions(instructions?.items);
  const instruction = items.find(i => i.id === (instructionId ?? defaultInstructionId(instructions)));

  useEffect(() => {
    if (engine && engine.id !== engineId) {
      setEngineId(engine.id);
      setEffort(cur => (engineId ? effortFor(engine, cur) : engine.default_effort));
    }
  }, [engine?.id]);

  const timeoutOk = validTimeout(timeout);
  const ready = !busy && timeoutOk && engine?.connected && instruction?.compatible && instructions?.schema_sha256;
  const usage = engine?.account === 'claude' ? planUsageText(account?.claude?.plan_usage) : '';
  const openSettings = e => {
    if (plainClick(e)) {
      e.preventDefault();
      onSettings();
    }
  };
  const missing = [...new Set(engines.filter(e => !e.connected).map(e => e.account))]
    .map(a => `${accountLabel(a)}: ${connectHint({ account: a })}.`)
    .join(' ');
  const notice = extractNotice(working, instruction);
  const fastReq = Boolean(engine && (engine.fast_mode === 'always' || (engine.fast_mode === 'optional' && fast)));
  const groups = ['chatgpt', 'claude', 'antigravity']
    .map(k => ({ key: k, label: GROUP_LABELS[k] || k, items: engines.filter(e => e.group === k) }))
    .filter(g => g.items.length);

  function submit(e) {
    e.preventDefault();
    if (!ready) return;
    onStart({
      engine: engine.id,
      effort: effortFor(engine, effort),
      timeout_minutes: Number(timeout),
      service_tier: fastReq ? 'priority' : null,
      instruction_id: instruction.id,
      instruction_sha256: instruction.sha256,
      schema_sha256: instructions.schema_sha256,
    });
  }

  function handleEngineChange(_, d) {
    const next = engines.find(i => i.id === d.value);
    if (next?.connected) {
      setEngineId(d.value);
      setEffort(cur => effortFor(next, cur));
    }
  }

  return <Modal
    dialogRef={dialogRef}
    className="extract-modal"
    label="Start an extraction"
    title="Start an extraction"
    onClose={onClose}
    closeDisabled={busy}
  >
    {!account && !accountError && <Loading label="Checking your accounts"/>}
    {accountError || (account && !engine) ? <>
      <p className={!accountError ? 'extract-explain' : undefined}>{accountError
        ? 'Extractions run on the Google AI, Claude, or ChatGPT plan of the person who starts them, and your account status could not be loaded.'
        : 'The selected engine is unavailable. Reload the page to check the current engines.'}</p>
      {accountError && <p className="run-error mono">{accountError}</p>}
      <div className="modal-actions">
        <Button appearance="secondary" onClick={onClose}>Close</Button>
        <Button as="a" appearance="primary" href="/settings" onClick={openSettings}>Open settings</Button>
      </div>
    </> : account && <form onSubmit={submit}>
      <Field label="Engine" hint={missing ? <>{missing} <a className="header-link" href="/settings" onClick={openSettings}>Open settings</a></> : undefined}>
        <Select value={engine.id} onChange={handleEngineChange}>
          {groups.map(g => (
            <optgroup key={g.key} label={g.label}>
              {g.items.map(i => (
                <option key={i.id} value={i.id} disabled={!i.connected}>
                  {i.label}{i.experimental ? ' (experimental)' : ''}{i.connected ? '' : ` — ${connectHint(i)}`}
                </option>
              ))}
            </optgroup>
          ))}
        </Select>
      </Field>
      {engine.experimental && engine.note && (
        <p className="extract-warning tone-warning"><WarningIcon size={16} aria-hidden="true"/><span>{engine.note}</span></p>
      )}
      {!engine.experimental && engine.note && <p className="extract-info">{engine.note}</p>}
      {engine.fast_mode === 'optional' && (
        <Field label="Service" hint="Fast service uses more of your ChatGPT plan.">
          <Checkbox label="Fast service" checked={fast} onChange={(_, d) => setFast(Boolean(d.checked))}/>
        </Field>
      )}
      <Field label="Effort">
        <Select value={effortFor(engine, effort)} onChange={(_, d) => setEffort(d.value)}>
          {engine.efforts.map(v => <option key={v} value={v}>{v}</option>)}
        </Select>
      </Field>
      <Field
        label="Instruction"
        hint={instructionsError || (instructions && !instruction?.compatible ? 'Choose an instruction for the current schema.' : instructions?.schema_version)}
      >
        {instructions ? (
          <Select value={instruction?.id || ''} onChange={(_, d) => setInstructionId(d.value)}>
            {!instruction && <option value="" disabled>Choose an instruction</option>}
            {items.map(i => (
              <option key={i.id} value={i.id} disabled={!i.compatible}>
                {instructionOptionLabel(i)}{!i.compatible ? ' · incompatible' : ''}
              </option>
            ))}
          </Select>
        ) : !instructionsError && <Loading label="Loading instructions"/>}
      </Field>
      {notice && <p className="extract-warning tone-warning"><WarningIcon size={16} aria-hidden="true"/><span>{notice}</span></p>}
      <Field
        label="Time limit (minutes)"
        validationState={timeoutOk ? 'none' : 'error'}
        validationMessage={timeoutOk ? undefined : `A whole number from ${TIMEOUT_RANGE[0]} to ${TIMEOUT_RANGE[1]}`}
      >
        <Input
          className="mono"
          type="number"
          min={TIMEOUT_RANGE[0]}
          max={TIMEOUT_RANGE[1]}
          step={1}
          value={timeout}
          onChange={(_, d) => setTimeoutMinutes(d.value)}
        />
      </Field>
      <p className="extract-summary mono">{runSummary(effortFor(engine, effort), user, engine, instruction?.label || '…')}</p>
      {fastReq && <p className="extract-info">Fast service requested</p>}
      {account.parallel_limits && <p className="extract-info">Up to {account.parallel_limits.per_user} runs at once on your account. Extra runs wait.</p>}
      {usage && <p className="extract-usage mono">{accountLabel(engine.account)} plan usage · {usage}</p>}
      {error && <p className="run-failure tone-error" role="alert">{error}</p>}
      <div className="modal-actions">
        <Button appearance="secondary" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button type="submit" appearance="primary" disabled={!ready}>{busy ? 'Starting…' : 'Start extraction'}</Button>
      </div>
    </form>}
  </Modal>;
}
