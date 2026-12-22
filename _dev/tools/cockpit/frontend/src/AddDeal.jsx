import { useEffect, useRef, useState } from 'react';
import { Button, Field, Input } from '@fluentui/react-components';
import { ArrowLeftIcon, MagnifyingGlassIcon } from '@phosphor-icons/react';
import { dealsAction, formatBytes, json, LOOKUP_ACTIVE, seedAction, seedReview, validName, validSlug } from './api';
import { Empty, Loading, Message, Modal } from './ui';

export default function AddDealDialog({ session, dialogRef, onClose, onOpen, onAdded }) {
  const [tab, setTab] = useState('seed');
  const [query, setQuery] = useState('');
  const [results, setResults] = useState(null);
  const [searchError, setSearchError] = useState('');
  const [url, setUrl] = useState('');
  const [seedRow, setSeedRow] = useState(null);
  const [lookup, setLookup] = useState(null);
  const [choice, setChoice] = useState({ document: '', name: '', slug: '' });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const searchSerial = useRef(0);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setResults(null);
      setSearchError('');
      return;
    }
    const s = ++searchSerial.current;
    const t = setTimeout(() => {
      json(`/api/seed?${new URLSearchParams({ q })}`)
        .then(d => {
          if (s === searchSerial.current) {
            setResults(d?.rows || []);
            setSearchError('');
          }
        })
        .catch(e => {
          if (s === searchSerial.current) setSearchError(e.message);
        });
    }, 200);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    if (!lookup || !LOOKUP_ACTIVE.has(lookup.state)) return;
    const t = setTimeout(async () => {
      try {
        const next = await json(`/api/lookup/${lookup.id}`);
        setLookup(next);
        if (next.state === 'completed' && next.result) {
          setChoice({
            document: next.result.preselected || '',
            name: next.result.suggested?.name || '',
            slug: next.result.suggested?.slug || '',
          });
        }
      } catch (e) {
        setLookup(c => c && { ...c, state: 'failed', error: e.message });
      }
    }, 1000);
    return () => clearTimeout(t);
  }, [lookup]);

  async function startLookup(link, row = null) {
    setError('');
    setBusy(true);
    setSeedRow(row);
    try {
      const payload = { action: 'lookup', url: link, ...(row ? { seed_deal: row.deal } : {}) };
      setLookup((await dealsAction(session, payload)).lookup);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function chooseSeed(row) {
    const action = seedAction(row);
    if (action === 'open') {
      onOpen(row.deal);
    } else if (action === 'lookup') {
      startLookup(row.index_url, row);
    } else {
      setSeedRow(row);
      setTab('link');
      setUrl('');
      setError('');
    }
  }

  async function add(extract) {
    setError('');
    setBusy(true);
    try {
      const res = await dealsAction(session, {
        action: 'add',
        lookup_id: lookup.id,
        document: choice.document,
        slug: choice.slug.trim(),
        name: choice.name.trim(),
      });
      onAdded(res.slug, extract);
    } catch (e) {
      setError(`The deal could not be added: ${e.message}`);
      setBusy(false);
    }
  }

  const back = () => {
    setLookup(null);
    setError('');
    setChoice({ document: '', name: '', slug: '' });
  };

  const result = lookup?.state === 'completed' ? lookup.result : null;
  const chosen = result?.documents?.find(d => d.filename === choice.document);
  const ready = Boolean(chosen?.html && validSlug(choice.slug.trim()) && validName(choice.name));

  return <Modal dialogRef={dialogRef} className="add-deal-modal" label="Add a deal" title="Add a deal" closeDisabled={busy} onClose={onClose}>
    {!lookup && <>
      <div className="segmented" role="tablist" aria-label="Source">
        {[['seed', 'Search the deal list'], ['link', 'Paste a link']].map(([k, l]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={tab === k}
            className={tab === k ? 'active' : ''}
            onClick={() => {
              setTab(k);
              setError('');
            }}
          >
            {l}
          </button>
        ))}
      </div>
      {tab === 'seed' ? <div className="seed-search">
        <Field label="Deal name"><Input data-autofocus value={query} contentBefore={<MagnifyingGlassIcon size={16} aria-hidden="true"/>} placeholder="Type part of a target name" onChange={(_, d) => setQuery(d.value)}/></Field>
        {searchError && <p className="run-error mono">{searchError}</p>}
        {results && !results.length && <Empty>No deals match.</Empty>}
        {results?.length > 0 && <ul className="seed-results" aria-label="Matching deals">
          {results.map(row => {
            const rev = seedReview(row.status);
            const act = seedAction(row);
            return <li key={row.deal}>
              <div><strong>{row.target_name}</strong><small className="mono">{row.deal} · {row.form_type} · {row.date_filed}</small>{rev && <small className="tone-warning">Needs review: {rev}</small>}</div>
              <Button appearance={act === 'open' ? 'subtle' : 'secondary'} disabled={busy} onClick={() => chooseSeed(row)}>{act === 'open' ? 'Open' : act === 'lookup' ? 'Choose' : 'Paste link'}</Button>
            </li>;
          })}
        </ul>}
      </div> : <form onSubmit={e => {
        e.preventDefault();
        if (url.trim()) startLookup(url.trim(), seedRow);
      }}>
        {seedRow && <p>The deal list has no usable link for <strong>{seedRow.target_name}</strong> ({seedReview(seedRow.status)}). Paste the filing's EDGAR link.</p>}
        <Field label="EDGAR link" hint="A filing index (…-index.htm), a complete submission (.txt) or a document under www.sec.gov/Archives/edgar/data/">
          <Input data-autofocus className="mono" value={url} onChange={(_, d) => setUrl(d.value)} placeholder="https://www.sec.gov/Archives/edgar/data/…"/>
        </Field>
        <div className="modal-actions"><Button type="submit" appearance="primary" disabled={busy || !url.trim()}>{busy ? 'Looking up…' : 'Look up'}</Button></div>
      </form>}
    </>}
    {lookup && LOOKUP_ACTIVE.has(lookup.state) && <Loading label="Fetching the filing from EDGAR"/>}
    {lookup?.state === 'failed' && <>
      <Message type="error" title="The filing could not be fetched." detail={lookup.error}/>
      <div className="modal-actions"><Button appearance="secondary" icon={<ArrowLeftIcon size={16}/>} onClick={back}>Back</Button></div>
    </>}
    {result && <form className="lookup-result" onSubmit={e => {
      e.preventDefault();
      if (ready) add(false);
    }}>
      <p className="mono lookup-head">{[result.form_type, result.date_filed && `filed ${result.date_filed}`, result.header?.subject_company || result.header?.filer].filter(Boolean).join(' · ')}</p>
      {result.warnings?.map(w => <Message key={w} type="warning" title={w}/>)}
      <fieldset className="document-choice">
        <legend>Document to read</legend>
        {result.documents.map(doc => <label key={doc.filename} className={doc.html ? '' : 'disabled'}>
          <input type="radio" name="document" value={doc.filename} checked={choice.document === doc.filename} disabled={!doc.html} onChange={() => setChoice(c => ({ ...c, document: doc.filename }))}/>
          <span><span className="mono">{doc.type}</span> {doc.description && doc.description !== doc.type ? doc.description : ''}
            <small className="mono">{doc.filename} · {formatBytes(doc.bytes)}{doc.html ? '' : ' · not HTML'}</small></span>
        </label>)}
      </fieldset>
      {chosen && !chosen.background && <Message type="warning" title="This document has no “Background of the Merger” or similar heading." detail="You can still add it."/>}
      <Field label="Deal name" validationState={validName(choice.name) ? 'none' : 'error'} validationMessage={validName(choice.name) ? undefined : 'Give the deal a name (up to 120 characters)'}>
        <Input value={choice.name} onChange={(_, d) => setChoice(c => ({ ...c, name: d.value }))}/>
      </Field>
      <Field label="Short name" hint="Used in links and file names; cannot be changed later" validationState={validSlug(choice.slug.trim()) ? 'none' : 'error'} validationMessage={validSlug(choice.slug.trim()) ? undefined : 'Lower-case letters, digits and hyphens'}>
        <Input className="mono" value={choice.slug} onChange={(_, d) => setChoice(c => ({ ...c, slug: d.value }))}/>
      </Field>
      {result.seed && <p className="lookup-source">From deal list row <span className="mono">{result.seed.deal}</span>.</p>}
      {error && <p className="run-failure tone-error" role="alert">{error}</p>}
      <div className="modal-actions">
        <Button appearance="secondary" icon={<ArrowLeftIcon size={16}/>} disabled={busy} onClick={back}>Back</Button>
        <Button type="submit" appearance="secondary" disabled={busy || !ready}>{busy ? 'Adding…' : 'Add'}</Button>
        <Button appearance="primary" disabled={busy || !ready} onClick={() => add(true)}>Add and start a run</Button>
      </div>
    </form>}
    {!result && error && <p className="run-failure tone-error" role="alert">{error}</p>}
  </Modal>;
}
