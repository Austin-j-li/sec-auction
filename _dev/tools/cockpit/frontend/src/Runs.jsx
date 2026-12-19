import { useEffect, useState } from 'react';
import { Button, Checkbox, Field, Input, Select } from '@fluentui/react-components';
import { StopIcon, WarningIcon, XIcon } from '@phosphor-icons/react';
import { count } from './api';
import { exportLinks } from './downloads';
import { defaultInstructionId, instructionOptionLabel, orderInstructions } from './instructions.js';
import { accountLabel, activeRunLabel, CANCELLABLE_STATES, checkerLabel, connectHint, DEFAULT_TIMEOUT, effortFor, extractNotice, failureText, formatElapsed, GROUP_LABELS, isActive, jobElapsed, jobEngineLabel, jobInstructionLabel, pickEngine, planUsageText, runSummary, STATE_LABELS, stateTone, TIMEOUT_RANGE, usageText, validTimeout } from './runs.js';
import { displayName, shortTime } from './trace';
import { Dot, Empty, Loading, Message } from './ui';

export function RunBadge({ jobs, onOpen }) {
  const [now, setNow] = useState(Date.now());
  const label = activeRunLabel(jobs, now);
  useEffect(() => {
    if (!label) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [Boolean(label)]);
  if (!label) return null;
  return <button type="button" className="run-badge" onClick={onOpen} title="Open the Runs tab"><Dot tone="warning"/><span className="mono">{label}</span></button>;
}

export function RunsTab({ jobs, error, loading, canCancel, onCancel, onOpenVersion, deal, hiddenCount = 0, showHidden, onShowHidden }) {
  const [now, setNow] = useState(Date.now());
  const anyActive = (jobs || []).some(isActive);
  useEffect(() => {
    if (!anyActive) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [anyActive]);
  const known = new Set((deal.versions || []).map(version => version.id));
  const archive = deal.workbooks || [];
  const books = archive.filter(book => !book.hidden || showHidden);
  const hidden = hiddenCount + archive.filter(book => book.hidden).length;
  return <div className="runs-tab paper-column">
    {books.length > 0 && <details className="workbook-archive" open={deal.pending}>
      <summary>{count(books.length, 'archived workbook')}</summary>
      {books.map(book => <div key={book.id}>
        <a href={exportLinks(deal.slug, book.id).xlsx.href} download>
          {book.label || book.id} · {shortTime(book.started_at)} · Excel
        </a>
        {book.revisions.map(n => <a key={n} href={exportLinks(deal.slug, `archive:${n}`).json.href} download>
          Revision {n} · Saved sheets and review notes · JSON
        </a>)}
      </div>)}
    </details>}
    <div className="section-head">
      <h2>Extraction runs</h2>
      <span className="head-count mono">{jobs ? count(jobs.length, 'run') : ''}</span>
    </div>
    <p className="section-note">The model gets only the instruction, JSON schema, and this deal’s filing. It can repair mechanical errors once. A successful run creates a read-only original. You decide whether to use it as the base for an existing working copy.</p>
    {hidden > 0 && <Checkbox className="hidden-toggle" label={`Show hidden versions (${hidden})`} checked={showHidden} onChange={(_, data) => onShowHidden(Boolean(data.checked))}/>}
    {error && <Message type="error" title="Runs could not be loaded." detail={error}/>}
    {loading && !jobs && <Loading label="Loading runs"/>}
    {jobs && !jobs.length && !error && !archive.length && <Empty>No extraction runs for this deal yet.</Empty>}
    {jobs?.map(job => {
      const failure = ['failed', 'timed_out', 'cancelled'].includes(job.state) ? failureText(job) : null;
      const result = job.result || {}, checker = result.checker;
      const elapsed = formatElapsed(jobElapsed(job, now));
      const repaired = Boolean(checker?.repaired || job.params?.repaired);
      const checkerParts = checker ? [
        checkerLabel(checker),
        count(checker.errors ?? 0, 'error'),
        count(checker.warnings ?? 0, 'warning'),
        checker.block_flags ? count(checker.block_flags, 'hard block') : '',
        checker.high_flags ? count(checker.high_flags, 'high flag') : '',
      ].filter(Boolean).join(' · ') : '';
      const meta = [
        elapsed && (isActive(job) ? `${elapsed} so far` : elapsed),
        usageText(result.usage),
        checkerParts,
      ].filter(Boolean);
      return <article className="run-item" key={job.id} data-state={job.state}>
        <div className="run-head">
          <div>
            <strong>
              <Dot tone={stateTone(job.state)}/>
              {STATE_LABELS[job.state] || job.state}
              {job.cancel_requested && isActive(job) ? ' · cancelling' : ''}
              {repaired && <span className="status-badge badge-repaired mono" title={checker?.pass1_errors != null ? `Pass 1 had ${count(checker.pass1_errors, 'mechanical error')}` : undefined}>Auto-repaired</span>}
              {checker?.block_flags > 0 && <span className="status-badge badge-block mono">{count(checker.block_flags, 'hard block')}</span>}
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

export function ExtractDialog({ user, account, accountError, instructions, instructionsError, busy, error, onStart, onClose, onSettings, dialogRef, working = null }) {
  const engines = account?.engines || [];
  const [engineId, setEngineId] = useState(null);
  const [effort, setEffort] = useState(null);
  const [fast, setFast] = useState(false);
  const [showEarlier, setShowEarlier] = useState(false);
  const [instructionId, setInstructionId] = useState(null);
  const [timeout, setTimeoutMinutes] = useState(String(DEFAULT_TIMEOUT));
  const currentEngines = engines.filter(item => !item.legacy);
  const earlierEngines = engines.filter(item => item.legacy);
  const visibleEngines = showEarlier ? engines : currentEngines;
  const engine = pickEngine(visibleEngines, engineId, account?.default_engine);
  const items = orderInstructions(instructions?.items);
  const instruction = items.find(item => item.id === (instructionId ?? defaultInstructionId(instructions)));

  useEffect(() => { if (engine && engine.id !== engineId) { setEngineId(engine.id); setEffort(current => engineId ? effortFor(engine, current) : engine.default_effort); } }, [engine?.id]);
  const timeoutOk = validTimeout(timeout);
  const ready = !busy && timeoutOk && engine?.connected && instruction?.compatible && instructions?.schema_sha256;
  const usage = engine?.account === 'claude' ? planUsageText(account?.claude?.plan_usage) : '';
  const unavailable = engines.filter(item => !item.connected);
  const openSettings = event => { if (event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) { event.preventDefault(); onSettings(); } };
  const missing = [...new Set(unavailable.map(item => item.account))]
    .map(name => `${accountLabel(name)}: ${connectHint({ account: name })}.`).join(' ');
  const warning = engine?.experimental && engine?.note ? engine.note : '';
  const info = !engine?.experimental && engine?.note ? engine.note : '';
  const notice = extractNotice(working, instruction);
  const fastRequested = Boolean(engine && (engine.fast_mode === 'always' || (engine.fast_mode === 'optional' && fast)));
  const groups = ['chatgpt', 'claude', 'antigravity']
    .map(key => ({ key, label: GROUP_LABELS[key] || key, items: currentEngines.filter(item => item.group === key) }))
    .filter(group => group.items.length > 0);

  function chooseEngine(id) {
    const next = visibleEngines.find(item => item.id === id);
    if (!next?.connected) return;
    setEngineId(id); setEffort(current => effortFor(next, current));
  }
  function toggleEarlier(checked) {
    setShowEarlier(checked);
    if (!checked && engine?.legacy) {
      const fallback = pickEngine(currentEngines, null, account?.default_engine);
      if (fallback) {
        setEngineId(fallback.id);
        setEffort(current => effortFor(fallback, current));
      }
    }
  }
  function submit(event) {
    event.preventDefault();
    if (!ready) return;
    onStart({
      engine: engine.id,
      effort: effortFor(engine, effort),
      timeout_minutes: Number(timeout),
      service_tier: fastRequested ? 'priority' : null,
      instruction_id: instruction.id,
      instruction_sha256: instruction.sha256,
      schema_sha256: instructions.schema_sha256,
    });
  }
  return <div className="modal-backdrop" role="presentation">
    <div className="modal extract-modal" ref={dialogRef} role="dialog" aria-modal="true" aria-label="Start an extraction">
      <div className="modal-head">
        <h2>Start an extraction</h2>
        <Button appearance="subtle" className="icon-button" onClick={onClose} aria-label="Close" icon={<XIcon size={16}/>}/>
      </div>
      {!account && !accountError && <Loading label="Checking your accounts"/>}
      {accountError ? <>
        <p>Extractions run on the Google AI, Claude, or ChatGPT plan of the person who starts them, and your account status could not be loaded.</p>
        <p className="run-error mono">{accountError}</p>
        <div className="modal-actions">
          <Button appearance="secondary" onClick={onClose}>Close</Button>
          <Button as="a" appearance="primary" href="/settings" onClick={openSettings}>Open settings</Button>
        </div>
      </> : account && !engine ? <>
        <p className="extract-explain">The selected engine is unavailable. Reload the page to check the current engines.</p>
        <div className="modal-actions">
          <Button appearance="secondary" onClick={onClose}>Close</Button>
          <Button as="a" appearance="primary" href="/settings" onClick={openSettings}>Open settings</Button>
        </div>
      </> : account && <form onSubmit={submit}>
        <Field label="Engine" hint={missing ? <>{missing} <a className="header-link" href="/settings" onClick={openSettings}>Open settings</a></> : undefined}>
          <Select value={engine.id} onChange={(_, data) => chooseEngine(data.value)}>
            {groups.map(group => <optgroup key={group.key} label={group.label}>
              {group.items.map(item => <option key={item.id} value={item.id} disabled={!item.connected}>{item.label}{item.experimental ? ' (experimental)' : ''}{item.connected ? '' : ` — ${connectHint(item)}`}</option>)}
            </optgroup>)}
            {showEarlier && earlierEngines.length > 0 && <optgroup label="Earlier models">
              {earlierEngines.map(item => <option key={item.id} value={item.id} disabled={!item.connected}>{item.label}{item.connected ? '' : ` — ${connectHint(item)}`}</option>)}
            </optgroup>}
          </Select>
        </Field>
        {earlierEngines.length > 0 && <Checkbox className="earlier-toggle" label={`Show earlier GPT models (${earlierEngines.map(item => item.label).join(', ')})`} checked={showEarlier} onChange={(_, data) => toggleEarlier(Boolean(data.checked))}/>}
        {warning && <p className="extract-warning tone-warning"><WarningIcon size={16} aria-hidden="true"/><span>{warning}</span></p>}
        {info && <p className="extract-info">{info}</p>}
        {engine.fast_mode === 'optional' && <Field label="Service" hint="Fast service uses more of your ChatGPT plan.">
          <Checkbox label="Fast service" checked={fast} onChange={(_, data) => setFast(Boolean(data.checked))}/>
        </Field>}
        <Field label="Effort">
          <Select value={effortFor(engine, effort)} onChange={(_, data) => setEffort(data.value)}>
            {engine.efforts.map(value => <option key={value} value={value}>{value}</option>)}
          </Select>
        </Field>
        <Field label="Instruction" hint={instructionsError || (instructions && !instruction?.compatible ? 'Choose an instruction for the current schema.' : instructions?.schema_version)}>
          {instructions ? <Select value={instruction?.id || ''} onChange={(_, data) => setInstructionId(data.value)}>
            {!instruction && <option value="" disabled>Choose an instruction</option>}
            {items.map(item => <option key={item.id} value={item.id} disabled={!item.compatible}>{instructionOptionLabel(item)}{!item.compatible ? ' · incompatible' : ''}</option>)}
          </Select> : !instructionsError && <Loading label="Loading instructions"/>}
        </Field>
        {notice && <p className="extract-warning tone-warning"><WarningIcon size={16} aria-hidden="true"/><span>{notice}</span></p>}
        <Field label="Time limit (minutes)" validationState={timeoutOk ? 'none' : 'error'} validationMessage={timeoutOk ? undefined : `A whole number from ${TIMEOUT_RANGE[0]} to ${TIMEOUT_RANGE[1]}`}>
          <Input className="mono" type="number" min={TIMEOUT_RANGE[0]} max={TIMEOUT_RANGE[1]} step={1} value={timeout} onChange={(_, data) => setTimeoutMinutes(data.value)}/>
        </Field>
        <p className="extract-summary mono">{runSummary(effortFor(engine, effort), user, engine, instruction?.label || '…')}</p>
        {fastRequested && <p className="extract-info">Fast service requested</p>}
        {account.parallel_limits && <p className="extract-info">Up to {account.parallel_limits.per_user} runs at once on your account. Extra runs wait.</p>}
        {usage && <p className="extract-usage mono">{accountLabel(engine.account)} plan usage · {usage}</p>}
        {error && <p className="run-failure tone-error" role="alert">{error}</p>}
        <div className="modal-actions">
          <Button appearance="secondary" onClick={onClose}>Cancel</Button>
          <Button type="submit" appearance="primary" disabled={!ready}>{busy ? 'Starting…' : 'Start extraction'}</Button>
        </div>
      </form>}
    </div>
  </div>;
}
