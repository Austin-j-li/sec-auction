import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Input, Spinner } from '@fluentui/react-components';
import { ArrowDownIcon, ArrowUpIcon, MagnifyingGlassIcon, WarningCircleIcon, WarningIcon } from '@phosphor-icons/react';
import { filingRanges, segments, text } from './api';
import { Message } from './ui';

export default function Filing({ filing, loading, error, deal, selectedId, scrollRequest, searchRequest, onSelectEvent, onQuoteSelection }) {
  const pane = useRef(null);
  const [query, setQuery] = useState('');
  const [activeMatch, setActiveMatch] = useState(0);
  const [page, setPage] = useState('');
  const [pageError, setPageError] = useState('');
  const [selection, setSelection] = useState(null);
  const blocks = filing?.blocks || [];
  const events = deal?.doc?.events || [];
  const eventQuotes = deal?.event_quotes || {};
  const selectedIndex = events.findIndex(ev => ev.id === selectedId);
  const ranges = useMemo(() => filingRanges(events, eventQuotes, blocks), [events, eventQuotes, blocks]);
  const pageMap = useMemo(() => new Map((filing?.pages || []).map(p => [p.block, text(p.page)])), [filing]);
  const needle = query.trim();

  const matches = useMemo(() => {
    if (!needle) return [];
    const folded = needle.toLocaleLowerCase();
    const found = [];
    blocks.forEach((b, i) => {
      const hay = text(b.text).toLocaleLowerCase();
      for (let cur = 0; found.length < 5000;) {
        const at = hay.indexOf(folded, cur);
        if (at < 0) break;
        found.push({ block: i, offset: at });
        cur = at + Math.max(folded.length, 1);
      }
    });
    return found;
  }, [blocks, needle]);
  const matchPos = useMemo(() => new Map(matches.map((m, i) => [`${m.block}:${m.offset}`, i])), [matches]);
  const matchByBlock = useMemo(() => {
    const g = new Map();
    for (const m of matches) {
      if (!g.has(m.block)) g.set(m.block, []);
      g.get(m.block).push({ from: m.offset, to: m.offset + needle.length });
    }
    return g;
  }, [matches, needle]);

  const selQuote = selectedIndex >= 0 ? eventQuotes[events[selectedIndex].id] : null;
  useEffect(() => setActiveMatch(0), [query]);
  useEffect(() => {
    if (!searchRequest) return;
    setQuery(searchRequest.text || '');
    setActiveMatch(0);
    setPageError('');
    if (searchRequest.page) setPage(text(searchRequest.page).replace(/^p(?:p)?\.\s*/i, ''));
  }, [searchRequest]);
  useEffect(() => {
    if (!Number.isInteger(searchRequest?.block) || query !== searchRequest.text) return;
    const idx = matches.findIndex(m => m.block === searchRequest.block);
    if (idx >= 0) setActiveMatch(idx);
  }, [searchRequest, query, matches]);
  useEffect(() => {
    if (!filing || !searchRequest || query !== searchRequest.text || matches.length) return;
    if (Number.isInteger(searchRequest.block)) {
      const el = pane.current?.querySelector(`[data-block="${searchRequest.block}"]`);
      if (el) {
        el.scrollIntoView({ block: 'center' });
        return;
      }
    }
    const req = text(searchRequest.page).match(/\d+/)?.[0];
    const found = req && [...pageMap].find(([, n]) => n === req);
    if (found) pane.current?.querySelector(`[data-block="${found[0]}"]`)?.scrollIntoView({ block: 'start' });
  }, [searchRequest, query, filing, matches.length, pageMap]);
  useEffect(() => {
    if (!matches.length || !pane.current) return;
    const index = Math.min(activeMatch, matches.length - 1);
    pane.current.querySelector(`[data-search-index="${index}"]`)?.scrollIntoView({ block: 'center', behavior: 'instant' });
  }, [activeMatch, matches, searchRequest]);
  useEffect(() => {
    if (selectedIndex < 0 || !pane.current) return;
    const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth';
    pane.current.querySelector(`[data-row-index~="${selectedIndex}"]`)?.scrollIntoView({ block: 'center', behavior });
  }, [selectedId, selectedIndex, scrollRequest, selQuote?.start?.block, selQuote?.start?.offset, filing]);

  function captureSelection() {
    const sel = window.getSelection();
    if (!sel?.rangeCount || sel.isCollapsed) return setSelection(null);
    const r = sel.getRangeAt(0);
    const blockOf = n => (n.nodeType === Node.ELEMENT_NODE ? n : n.parentElement)?.closest?.('[data-block]');
    const sb = blockOf(r.startContainer);
    const eb = blockOf(r.endContainer);
    if (!sb || !eb || !pane.current?.contains(sb) || !pane.current?.contains(eb)) return setSelection(null);
    const frag = r.cloneContents();
    frag.querySelectorAll('.page-marker').forEach(n => n.remove());
    frag.querySelectorAll('.filing-block').forEach(n => n.after(document.createTextNode(' ')));
    const quote = text(frag.textContent).replace(/\s+/g, ' ').trim();
    if (!quote) return setSelection(null);
    const pageAt = idx => [...pageMap].filter(([i]) => i <= idx).at(-1)?.[1] || text(blocks[idx]?.page);
    const sp = pageAt(Number(sb.dataset.block));
    const ep = pageAt(Number(eb.dataset.block));
    setSelection({
      quote,
      page: sp && ep && sp !== ep ? `${sp}-${ep}` : sp || '',
      pageLabel: sp && ep && sp !== ep ? `pp. ${sp}–${ep}` : sp ? `p. ${sp}` : '',
    });
  }

  function jumpPage(e) {
    e.preventDefault();
    const found = [...pageMap].find(([, n]) => n.toLocaleLowerCase() === page.trim().toLocaleLowerCase());
    if (found) {
      setPageError('');
      pane.current?.querySelector(`[data-block="${found[0]}"]`)?.scrollIntoView({ block: 'start' });
    } else {
      setPageError(`Page ${page.trim()} was not found in this filing.`);
    }
  }

  const renderText = (block, index) => segments(block.text, ranges.get(index) || [], needle, matchByBlock.get(index) || []).map((p, pi) => {
    if (!p.rows.length && !p.search) return <React.Fragment key={pi}>{p.text}</React.Fragment>;
    const si = p.search ? matchPos.get(`${index}:${p.from}`) : undefined;
    const cls = [p.rows.length && 'quote-mark', p.rows.includes(selectedIndex) && 'selected', p.search && 'search-mark', p.search && si === Math.min(activeMatch, matches.length - 1) && 'current'].filter(Boolean).join(' ');
    return <mark key={pi} className={cls} data-row-index={p.rows.join(' ')} data-search-index={si}
      onClick={() => p.rows.length && onSelectEvent?.(events[p.rows[0]].id, true)}
      title={p.rows.length ? p.rows.map(i => text(events[i]?.id)).join(', ') : undefined}>{p.text}</mark>;
  });

  return <section className="filing-pane" aria-label="SEC filing">
    <div className="filing-tools">
      <div className="filing-caption"><strong>SEC filing</strong><span className="mono">{[deal?.filing?.form_type, deal?.filing?.date_filed].filter(Boolean).join(' · ')}</span></div>
      <div className="filing-search">
        <Input aria-label="Search filing" contentBefore={<MagnifyingGlassIcon size={16}/>} placeholder="Search filing" value={query} onChange={(_, d) => setQuery(d.value)}/>
        <span className="search-count mono" aria-live="polite">{query ? `${matches.length ? activeMatch + 1 : 0} / ${matches.length}` : ''}</span>
        <Button appearance="subtle" className="icon-button" icon={<ArrowUpIcon size={16}/>} aria-label="Previous match" disabled={!matches.length} onClick={() => setActiveMatch(i => (i - 1 + matches.length) % matches.length)}/>
        <Button appearance="subtle" className="icon-button" icon={<ArrowDownIcon size={16}/>} aria-label="Next match" disabled={!matches.length} onClick={() => setActiveMatch(i => (i + 1) % matches.length)}/>
      </div>
      <form className="page-jump" onSubmit={jumpPage}>
        <label htmlFor="filing-page">Page</label>
        <Input
          id="filing-page"
          input={{ className: 'mono' }}
          value={page}
          onChange={(_, d) => {
            setPage(d.value);
            setPageError('');
          }}
          placeholder="e.g. 31"
        />
        <Button appearance="secondary" type="submit" disabled={!page.trim()}>Go</Button>
      </form>
    </div>
    {pageError && <div className="page-error" role="alert"><WarningCircleIcon size={16} aria-hidden="true"/>{pageError}</div>}
    {selection && onQuoteSelection && <div className="selection-action">
      <span>{selection.quote}{selection.pageLabel ? ` (${selection.pageLabel})` : ''}</span>
      <Button
        appearance="primary"
        onClick={() => {
          onQuoteSelection(selection);
          setSelection(null);
        }}
      >
        Use selected text for quote
      </Button>
    </div>}
    {loading && <div className="pane-state"><Spinner size="tiny" label="Loading filing"/></div>}
    {error && <div className="pane-state"><Message type="error" title="The filing could not be loaded." detail={error}/></div>}
    {!loading && !error && <div className="filing-scroll" ref={pane} onMouseUp={captureSelection} onKeyUp={captureSelection}>
      <div className="filing-paper">
        {blocks.map((block, index) => <React.Fragment key={index}>
          {pageMap.has(index) && <div className={`page-marker ${deal?.pages_reliable ? '' : 'approximate'}`}>
            Page <span className="mono">{pageMap.get(index)}</span>
            {!deal?.pages_reliable && <span className="approximate-note"><WarningIcon size={12} aria-hidden="true"/> (approximate)</span>}
          </div>}
          <div data-block={index} tabIndex={block.kind === 'row' ? -1 : undefined} className={`filing-block ${block.kind === 'h' ? 'heading' : block.kind === 'row' ? 'table-row' : ''} ${index === deal?.background_block ? 'background-start' : ''}`}>{renderText(block, index)}</div>
        </React.Fragment>)}
      </div>
    </div>}
  </section>;
}
