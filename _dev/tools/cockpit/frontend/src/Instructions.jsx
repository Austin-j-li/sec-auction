import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Checkbox, Field, Input, Textarea } from '@fluentui/react-components';
import { CopySimpleIcon, FloppyDiskIcon, PaperPlaneTiltIcon, StarIcon } from '@phosphor-icons/react';
import { count, formatBytes, instructionPath, instructionsAction, json, text } from './api';
import {
  defaultInstructionId, foldRows, inlineChange, instructionByline, isDraft, lineDiff,
  nameProblem, NOTE_MAX, noteProblem, orderInstructions, REMINDER, sha7, sideBySide,
  TEXT_MAX_BYTES, textBytes,
} from './instructions';
import { displayName, knownUser, shortTime } from './trace';
import { Dot, Empty, Loading, Message, Modal } from './ui';

const urlSelection = () => {
  const params = new URLSearchParams(location.search);
  const seq = params.get('seq');
  return { id: params.get('id'), seq: seq && /^\d+$/.test(seq) ? Number(seq) : null };
};

export default function InstructionsPage({ session, onDirtyChange }) {
  const [list, setList] = useState(null);
  const [listError, setListError] = useState('');
  const [selectedId, setSelectedId] = useState(() => urlSelection().id);
  const [seq, setSeq] = useState(() => urlSelection().seq);
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState('');
  const [seqView, setSeqView] = useState(null);
  const [draftText, setDraftText] = useState('');
  const [saveState, setSaveState] = useState('');
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [view, setView] = useState('text');
  const serial = useRef(0);
  const canWrite = Boolean(session.can_edit && knownUser(session.user));
  const item = detail?.item?.id === selectedId ? detail.item : null;
  const draft = isDraft(item);
  const dirty = Boolean(draft && seq == null && detail && draftText !== text(detail.text));

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty]);
  useEffect(() => () => onDirtyChange?.(false), []);
  useEffect(() => {
    document.title = 'Instructions · Ledger cockpit';
  }, []);

  const loadList = useCallback(async () => {
    try {
      const d = await json('/api/instructions');
      setList(d || { items: [] });
      setListError('');
      return d;
    } catch (e) {
      setListError(e.message);
      return null;
    }
  }, []);

  useEffect(() => {
    loadList().then(d => {
      if (!d) return;
      setSelectedId(cur => (
        cur && d.items?.some(x => x.id === cur)
          ? cur
          : defaultInstructionId(d) || d.items?.[0]?.id || null
      ));
    });
  }, [loadList]);

  const loadDetail = useCallback(async id => {
    const tok = ++serial.current;
    setDetailError('');
    setConflict(false);
    setSaveState('');
    try {
      const d = await json(instructionPath(id));
      if (tok === serial.current) {
        setDetail(d);
        setDraftText(text(d?.text));
      }
    } catch (e) {
      if (tok === serial.current) {
        setDetail(null);
        setDetailError(e.message);
      }
    }
  }, []);

  useEffect(() => {
    if (selectedId) loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  useEffect(() => {
    if (!selectedId) return;
    const p = new URLSearchParams({ id: selectedId, ...(seq != null ? { seq } : {}) });
    history.replaceState(null, '', `/instructions?${p}`);
  }, [selectedId, seq]);

  useEffect(() => {
    setSeqView(null);
    if (!selectedId || seq == null) return;
    let alive = true;
    json(instructionPath(selectedId, seq))
      .then(d => alive && setSeqView({ seq, text: text(d?.text), parent_text: d?.parent_text ?? null }))
      .catch(e => alive && setSeqView({ seq, error: e.message }));
    return () => {
      alive = false;
    };
  }, [selectedId, seq]);

  function select(id) {
    if (id === selectedId && seq == null) return;
    if (dirty && !window.confirm('This draft has unsaved changes. Discard them and open another version?')) return;
    setActionError('');
    setSeq(null);
    if (id !== selectedId) {
      setDetail(null);
      setSelectedId(id);
      setView('text');
    }
  }

  function applyDetail(d) {
    setDetail(d);
    setDraftText(text(d?.text));
    setConflict(false);
    if (d?.item?.id && d.item.id !== selectedId) {
      setSelectedId(d.item.id);
      setSeq(null);
      setView('text');
    }
  }

  async function act(action, after) {
    setBusy(true);
    setActionError('');
    try {
      after(await instructionsAction(session, action));
      return true;
    } catch (e) {
      setActionError(e.message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!dirty || saveState === 'saving' || conflict) return;
    setSaveState('saving');
    setActionError('');
    try {
      const d = await instructionsAction(session, {
        action: 'save',
        id: item.id,
        text: draftText,
        base_sha256: item.sha256,
      });
      setDetail(d);
      setDraftText(text(d?.text));
      setSaveState('saved');
      loadList();
    } catch (e) {
      setSaveState('');
      if (e.status === 409) {
        setConflict(true);
      } else {
        setActionError(`The draft could not be saved: ${e.message}`);
      }
    }
  }

  const items = orderInstructions(list?.items);
  const parentLabel = item?.parent_label || items.find(e => e.id === item?.parent_id)?.label || item?.parent_id;
  const edits = detail?.history || [];
  const bytes = draft ? textBytes(draftText) : 0;
  const tooLarge = bytes > TEXT_MAX_BYTES;
  const shownText = seq != null ? seqView?.text : draft ? draftText : text(detail?.text);
  const shownParent = seq != null ? seqView?.parent_text ?? detail?.parent_text : detail?.parent_text;
  const hasParent = shownParent != null;
  const entry = seq != null ? edits.find(e => e.seq === seq) : null;

  return <>
    <div className="overview-title"><h1>Instructions</h1><p>Each run gets exactly one instruction text, frozen when the run is requested. Published versions never change.</p></div>
    {listError && <Message type="error" title="The instructions could not be loaded." detail={listError}/>}
    {!list && !listError && <Loading label="Loading instructions"/>}
    {list && <div className="instructions-layout">
      <nav className="instruction-list" aria-label="Instruction versions">
        {!items.length && <Empty>No instruction versions yet.</Empty>}
        <ul>{items.map(e => <li key={e.id}>
          <button type="button" className={`instruction-entry ${e.id === selectedId ? 'selected' : ''}`} aria-current={e.id === selectedId ? 'true' : undefined} onClick={() => select(e.id)}>
            <strong>{e.label || e.name || e.id}{e.is_default && <span className="default-mark"><StarIcon size={12} weight="fill" aria-hidden="true"/>default</span>}</strong>
            <small><Dot tone={isDraft(e) ? 'warning' : 'success'}/>{instructionByline(e)}</small>
            {e.parent_id && <small>from {e.parent_label || e.parent_id}</small>}
          </button>
        </li>)}</ul>
      </nav>
      <section className="instruction-detail" aria-live="polite">
        {detailError && <Message type="error" title="This version could not be loaded." detail={detailError}/>}
        {!item && !detailError && selectedId && <Loading label="Loading the version"/>}
        {item && <>
          <div className="section-head instruction-head">
            <h2>{item.label || item.name}</h2>
            <span className="instruction-status"><Dot tone={draft ? 'warning' : 'success'}/>{draft ? 'Draft' : 'Published'}{item.is_default ? ' · default' : ''}</span>
            {canWrite && <span className="instruction-actions">
              {!draft && !item.is_default && (
                <Button
                  appearance="secondary"
                  icon={<StarIcon size={16}/>}
                  disabled={busy || !item.compatible}
                  onClick={() => {
                    const label = item.label || item.name;
                    const msg = `Make ${label} the default instruction? New extractions will preselect it; runs already started keep theirs.`;
                    if (!window.confirm(msg)) return;
                    act({ action: 'default', id: item.id }, d => {
                      if (d?.items) setList(d);
                      else loadList();
                      loadDetail(item.id);
                    });
                  }}
                >
                  Make default
                </Button>
              )}
              <Button
                appearance="secondary"
                icon={<CopySimpleIcon size={16}/>}
                disabled={busy}
                onClick={() => {
                  if (dirty && !window.confirm('This draft has unsaved changes. Discard them and start a new draft?')) return;
                  act({ action: 'draft', from: item.id }, d => {
                    applyDetail(d);
                    loadList();
                  });
                }}
              >
                New draft from this
              </Button>
              {draft && <Button appearance="primary" icon={<PaperPlaneTiltIcon size={16}/>} disabled={busy || dirty || seq != null} title={dirty ? 'Save the draft before publishing' : undefined} onClick={() => setPublishing(true)}>Publish…</Button>}
            </span>}
          </div>
          <dl className="settings-status instruction-meta">
            <div><dt>{draft ? 'Started' : 'Created'}</dt><dd><span>{displayName(item.created_by)} · <span className="mono">{shortTime(item.created_at)}</span></span></dd></div>
            {draft && item.updated_at && <div><dt>Last saved</dt><dd><span>{displayName(item.updated_by)} · <span className="mono">{shortTime(item.updated_at)}</span></span></dd></div>}
            {!draft && item.published_at && <div><dt>Published</dt><dd><span>{displayName(item.published_by)} · <span className="mono">{shortTime(item.published_at)}</span></span></dd></div>}
            {item.parent_id && <div><dt>Parent</dt><dd><button type="button" className="text-link" onClick={() => select(item.parent_id)}>{parentLabel}</button></dd></div>}
            <div><dt>SHA-256</dt><dd className="mono sha">{item.sha256}</dd></div>
            {edits.length > 0 && <div><dt>Edits</dt><dd>{count(edits.length, 'saved text')}</dd></div>}
          </dl>
          {item.note && <div className="instruction-note"><h3>Change note</h3><p>{item.note}</p></div>}
          {!item.compatible && <p className="section-note">This text cannot run with {list.schema_version}. Start a draft from the current default to update it.</p>}
          {actionError && <p className="settings-error tone-error" role="alert">{actionError}</p>}
          {seq != null && <div className="history-view-line">
            <span>{entry ? <>Edit {entry.seq} by {displayName(entry.author)} · <span className="mono">{shortTime(entry.at)} · {sha7(entry.sha256)}</span></> : `Edit ${seq}`} · read only</span>
            <Button appearance="subtle" className="link-button" onClick={() => setSeq(null)}>{draft ? 'Back to the draft' : 'Back to the current text'}</Button>
          </div>}
          {draft && seq == null && canWrite && <p className="section-note reminder">{REMINDER}</p>}
          <div className="instruction-view-bar">
            {hasParent ? <div className="segmented" role="group" aria-label="View">
              <button type="button" className={view === 'text' ? 'active' : ''} aria-pressed={view === 'text'} onClick={() => setView('text')}>{draft && seq == null && canWrite ? 'Edit' : 'Text'}</button>
              <button type="button" className={view === 'diff' ? 'active' : ''} aria-pressed={view === 'diff'} onClick={() => setView('diff')}>Changes from {parentLabel}</button>
            </div> : <span className="section-note">{item.parent_id ? 'The parent text is not available.' : 'No parent version to compare with.'}</span>}
            {draft && seq == null && <span className={`work-state ${dirty ? 'unsaved' : ''}`}>
              <Dot tone={dirty ? 'warning' : saveState === 'saved' ? 'success' : 'muted'}/>{saveState === 'saving' ? 'Saving…' : dirty ? 'Unsaved changes' : saveState === 'saved' ? 'Saved' : 'No unsaved changes'}
            </span>}
            {draft && seq == null && canWrite && <Button appearance="primary" icon={<FloppyDiskIcon size={16}/>} disabled={!dirty || saveState === 'saving' || conflict || tooLarge} onClick={save}>Save draft</Button>}
          </div>
          {conflict && (
            <Message type="warning" title="Someone saved this draft since you opened it.">
              <p>Your text is still in the editor but cannot be saved over theirs. Copy anything you want to keep, then reload to continue from the saved draft.</p>
              <div className="message-actions">
                <Button
                  appearance="secondary"
                  onClick={() => {
                    const msg = 'Reloading replaces your text with the saved draft. Copy anything you want to keep first. Reload now?';
                    if (dirty && !window.confirm(msg)) return;
                    loadDetail(item.id);
                    loadList();
                  }}
                >
                  Reload the draft
                </Button>
              </div>
            </Message>
          )}
          {tooLarge && <p className="settings-error tone-error">The text is {formatBytes(bytes)}; an instruction can be at most {formatBytes(TEXT_MAX_BYTES)}.</p>}
          {seq != null && seqView?.error ? <Message type="error" title="This edit could not be loaded." detail={seqView.error}/>
            : seq != null && !seqView ? <Loading label={`Loading edit ${seq}`}/>
            : view === 'diff' && hasParent ? <DiffView before={shownParent} after={shownText} beforeLabel={parentLabel} afterLabel={seq != null ? `Edit ${seq}` : draft ? 'This draft' : item.label}/>
            : draft && seq == null && canWrite ? (
              <Textarea
                className="instruction-editor"
                aria-label="Instruction text"
                value={draftText}
                resize="vertical"
                readOnly={saveState === 'saving'}
                onChange={(_, d) => {
                  setDraftText(d.value);
                  if (saveState === 'saved') setSaveState('');
                }}
                onKeyDown={e => {
                  if ((e.ctrlKey || e.metaKey) && e.key === 's') {
                    e.preventDefault();
                    save();
                  }
                }}
              />
            )
            : <pre className="instruction-text">{shownText}</pre>}
          {edits.length > 0 && <div className="instruction-history">
            <h3>Edit history</h3>
            <ol>{[...edits].reverse().map((e, i) => <li key={e.seq} className={e.seq === seq ? 'selected' : ''}>
              <span><strong>Edit {e.seq}</strong>{e.seq === 1 ? ' · started' : ''}{i === 0 ? ' · current text' : ''}</span>
              <span>{displayName(e.author)} · <span className="mono">{shortTime(e.at)} · {sha7(e.sha256)}</span></span>
              {e.seq === seq ? <span className="tone-muted">Shown above</span>
                : <Button appearance="subtle" className="link-button" onClick={() => (!dirty || window.confirm('Your unsaved text stays in the editor while you look. View this edit?')) && setSeq(e.seq)}>View</Button>}
            </li>)}</ol>
          </div>}
        </>}
      </section>
    </div>}
    {publishing && item && (
      <PublishDialog
        item={item}
        items={items}
        busy={busy}
        error={actionError}
        onPublish={(name, note) => act(
          { action: 'publish', id: item.id, name, note, base_sha256: item.sha256 },
          d => {
            applyDetail(d);
            setPublishing(false);
            loadList();
          },
        )}
        onClose={() => {
          setPublishing(false);
          setActionError('');
        }}
      />
    )}
  </>;
}

function DiffView({ before, after, beforeLabel, afterLabel }) {
  const deferred = useDeferredValue(after);
  const [all, setAll] = useState(false);
  const diff = useMemo(() => lineDiff(before, deferred), [before, deferred]);
  const rows = useMemo(() => {
    const full = sideBySide(diff.ops);
    return all ? full : foldRows(full, 2);
  }, [diff, all]);
  const changed = diff.added + diff.removed > 0;
  const cell = (side, pieces, tone) => (side
    ? (
      <>
        <td className="diff-n mono">{side.n}</td>
        <td className={`diff-line ${tone}`}>
          {pieces ? <>{pieces[0]}<span className="diff-mid">{pieces[1]}</span>{pieces[2]}</> : side.text || '\u00a0'}
        </td>
      </>
    )
    : <><td className="diff-n"/><td className="diff-line diff-empty"/></>);
  return <div className="diff-view">
    <div className="diff-summary">
      <span className="mono">{changed ? `${count(diff.removed, 'line')} removed · ${count(diff.added, 'line')} added` : 'No changes from the parent'}</span>
      {!diff.exact && <span className="tone-warning">Too many changes to match line by line; the changed stretch is shown as one block.</span>}
      {changed && <Checkbox label="Show all lines" checked={all} onChange={(_, d) => setAll(Boolean(d.checked))}/>}
    </div>
    {changed && <div className="diff-scroll"><table className="diff-table">
      <colgroup><col className="diff-num"/><col/><col className="diff-num"/><col/></colgroup>
      <thead><tr><th colSpan={2}>{beforeLabel}</th><th colSpan={2}>{afterLabel}</th></tr></thead>
      <tbody>{rows.map((r, i) => {
        if (r.kind === 'gap') return <tr key={i} className="diff-gap"><td colSpan={4}>{count(r.count, 'unchanged line')}</td></tr>;
        const p = r.kind === 'change' ? inlineChange(r.left.text, r.right.text) : null;
        return <tr key={i}>{cell(r.left, p?.left, r.kind === 'same' ? '' : 'diff-del')}{cell(r.right, p?.right, r.kind === 'same' ? '' : 'diff-add')}</tr>;
      })}</tbody>
    </table></div>}
  </div>;
}

function PublishDialog({ item, items, busy, error, onPublish, onClose }) {
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [tried, setTried] = useState(false);
  const ref = useRef(null);
  const nameErr = nameProblem(name, items);
  const noteErr = noteProblem(note);
  useEffect(() => {
    const prev = document.activeElement;
    ref.current?.querySelector('input')?.focus();
    const onKey = e => {
      if (e.key === 'Escape' && !busy) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
      prev?.focus?.();
    };
  }, [busy]);

  function handleSubmit(e) {
    e.preventDefault();
    setTried(true);
    if (!nameErr && !noteErr) onPublish(name.trim(), note.trim());
  }

  return <Modal dialogRef={ref} className="publish-modal" label="Publish this draft" title={`Publish ${item.label}`} onClose={onClose} closeDisabled={busy}>
    <p>Publishing freezes this text under a name. It can then be chosen for runs or made the default; it can never be edited again. The draft’s current text has SHA-256 <span className="mono">{sha7(item.sha256)}</span>.</p>
    <form onSubmit={handleSubmit}>
      <Field label="Name" hint="Letters, digits, “.”, “-”, “_” and spaces; at most 40 characters. Names are never reused." validationState={tried && nameErr ? 'error' : 'none'} validationMessage={tried && nameErr ? nameErr : undefined}>
        <Input className="mono" value={name} onChange={(_, d) => setName(d.value)} placeholder="e.g. Diligence clarification"/>
      </Field>
      <Field label="Change note" hint={`What changed and why. ${note.length}/${NOTE_MAX}`} validationState={tried && noteErr ? 'error' : 'none'} validationMessage={tried && noteErr ? noteErr : undefined}>
        <Textarea value={note} resize="vertical" rows={4} onChange={(_, d) => setNote(d.value)}/>
      </Field>
      <p className="section-note reminder">{REMINDER}</p>
      {error && <p className="run-failure tone-error" role="alert">{error}</p>}
      <div className="modal-actions">
        <Button appearance="secondary" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button type="submit" appearance="primary" disabled={busy}>{busy ? 'Publishing…' : 'Publish'}</Button>
      </div>
    </form>
  </Modal>;
}
