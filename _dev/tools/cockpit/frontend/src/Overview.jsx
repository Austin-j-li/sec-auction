import { useState } from 'react';
import { Button, Checkbox, Input, Select } from '@fluentui/react-components';
import { EyeIcon, PlusIcon, WarningCircleIcon, WarningIcon } from '@phosphor-icons/react';
import { count, hiddenLine, listedDeals, plainClick, REVIEW_STATUSES, reviewByline, reviewText } from './api';
import { Empty } from './ui';
import { displayName, tallyText } from './trace';
import { liveCheckText } from './runs.js';

function CheckLine({ check, blocked }) {
  if (!check && !blocked) return null;
  if (check?.status === 'unreadable') return <small className="mono tone-error">Unreadable</small>;
  const errors = check?.errors ?? 0;
  const subWarnings = check?.substantive_warnings ?? check?.warnings ?? 0;
  const blocks = check?.block_flags ?? 0;
  const highs = check?.high_flags ?? 0;
  const decisions = check?.decisions;
  const isBlocked = Boolean(blocked) || blocks > 0 || Boolean(check?.derive_error);
  return <small className="mono overview-badges" title={check ? liveCheckText(check) : undefined}>
    {isBlocked && <span className="status-badge badge-block"><WarningCircleIcon size={12} aria-hidden="true"/> Must fix{blocks > 0 ? ` (${blocks})` : ''}</span>}
    {errors > 0
      ? <span className="status-badge badge-error"><WarningCircleIcon size={12} aria-hidden="true"/> {count(errors, 'error')}</span>
      : <span>{count(errors, 'error')}</span>}
    {decisions != null ? ` · ${count(decisions, 'decision')}` : ''}
    {subWarnings > 0 ? ` · ${count(subWarnings, 'check')}` : ''}
    {highs > 0 && <span className="status-badge badge-high"><WarningIcon size={12} aria-hidden="true"/> {count(highs, 'high-priority alert')}</span>}
  </small>;
}

// "Alex · 1 run, 12 edits, 3 comments since you last looked"; nothing when nothing is new.
function UnseenLine({ unseen }) {
  const parts = Object.entries(unseen?.by || {})
    .map(([actor, counts]) => [actor, tallyText({ runs: counts?.runs || 0, edits: counts?.edits || 0, comments: counts?.comments || 0 })])
    .filter(([, summary]) => summary)
    .map(([actor, summary]) => `${displayName(actor)} · ${summary}`);
  if (!parts.length) return null;
  return <small className="unseen-line">{parts.join('; ')} since you last looked</small>;
}

export default function Overview({ deals, onOpen, onAdd, onUnhide }) {
  const [showHidden, setShowHidden] = useState(false);
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [unhiding, setUnhiding] = useState(null);
  const { rows, hiddenCount } = listedDeals(deals, showHidden);
  const needle = query.trim().toLowerCase();
  const filtered = rows.filter(item => {
    if (needle) {
      const hay = `${item.name || ''} ${item.target || ''} ${item.slug || ''} ${item.form_type || ''}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    if (statusFilter === 'pending') return Boolean(item.pending);
    if (statusFilter === 'historical') return item.compatible === false;
    if (statusFilter === 'blocked') return Boolean(item.blocked) || (item.check?.block_flags ?? 0) > 0;
    if (statusFilter === 'errors') return (item.check?.errors ?? 0) > 0 || item.check?.status === 'unreadable';
    if (statusFilter !== 'all') {
      if (item.compatible === false || item.pending) return false;
      const st = item.deal_review?.status || item.review_status || 'unreviewed';
      if (st !== statusFilter) return false;
    }
    return true;
  });
  const filtering = Boolean(needle) || statusFilter !== 'all';

  function onLinkClick(event, slug) {
    event.stopPropagation();
    if (!plainClick(event)) return;
    event.preventDefault();
    onOpen(slug);
  }
  function onRowKey(event, slug) {
    if (event.target !== event.currentTarget) return;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onOpen(slug); }
  }
  async function unhide(event, slug) {
    event.stopPropagation();
    setUnhiding(slug);
    try { await onUnhide(slug); } finally { setUnhiding(null); }
  }

  return <>
    <div className="overview-title">
      <h1>Deal ledgers</h1>
      <p><span className="mono">{filtering ? `${filtered.length} of ${count(rows.length, 'deal')}` : count(rows.length, 'deal')}</span> · open one to inspect the filing and edit its working copy</p>
      {onAdd && <Button appearance="secondary" className="add-deal-button" icon={<PlusIcon size={16}/>} onClick={onAdd}>Add deal</Button>}
    </div>
    {rows.length > 0 && <div className="overview-filters" role="search">
      <Input type="search" aria-label="Search deals" placeholder="Filter by deal, short name or form…" value={query} onChange={(_, d) => setQuery(d.value)}/>
      <Select aria-label="Filter by status" value={statusFilter} onChange={(_, d) => setStatusFilter(d.value)}>
        <option value="all">All statuses</option>
        {REVIEW_STATUSES.map(([val, label]) => <option key={val} value={val}>{label}</option>)}
        <option value="blocked">Must fix</option>
        <option value="historical">Historical · read only</option>
        <option value="errors">Has validation errors</option>
        <option value="pending">No current ledger</option>
      </Select>
      {filtering && <Button appearance="subtle" className="link-button" onClick={() => { setQuery(''); setStatusFilter('all'); }}>Clear</Button>}
    </div>}
    <div className="deal-table-wrap">
      <table className="deal-table">
        <thead>
          <tr>
            <th>Deal</th>
            <th>Filing</th>
            <th>Working copy</th>
            <th className="number">Events</th>
            <th className="number">Parties</th>
            <th className="number">Rounds</th>
            <th className="number">Questions</th>
            <th>Validation &amp; alerts</th>
            <th>Review state</th>
          </tr>
        </thead>
        <tbody>
          {filtered.map(item => <tr key={item.slug} className={item.hidden ? 'hidden-deal' : undefined} tabIndex={0} onClick={() => onOpen(item.slug)} onKeyDown={event => onRowKey(event, item.slug)}>
            <td>
              <a className="deal-link" href={`/deal/${item.slug}`} tabIndex={-1} onClick={event => onLinkClick(event, item.slug)}>{item.name || item.target || item.slug}</a>
              <small className="mono">{item.slug}</small>
              {item.active_jobs > 0 && <small className="running-line">Run in progress</small>}
              {item.hidden ? <small className="hidden-line"><span className="hidden-mark" title={hiddenLine(item)}>Hidden</span>
                {onUnhide && <Button appearance="subtle" className="link-button" icon={<EyeIcon size={14}/>} disabled={unhiding === item.slug} onClick={event => unhide(event, item.slug)}>Unhide</Button>}
              </small> : <UnseenLine unseen={item.unseen}/>}
            </td>
            <td className="mono">
              {item.form_type || '—'}
              <small>{item.date_filed || ''}</small>
            </td>
            <td>
              {item.pending ? (item.workbook_count ? 'Excel archive' : 'No run yet') : item.base_label || item.instruction_version || 'Working'}
              <small className="mono">{item.pending ? (item.workbook_count ? count(item.workbook_count, 'workbook') : '') : item.working_revision != null ? `Revision ${item.working_revision}` : ''}</small>
            </td>
            <td className="number mono">{item.rows ?? '—'}</td>
            <td className="number mono">{item.parties ?? '—'}</td>
            <td className="number mono">{item.rounds ?? '—'}</td>
            <td className="number mono">{item.questions ?? '—'}</td>
            <td>
              <span className="mono">{item.quotes_total != null ? (item.quotes_located != null ? `${item.quotes_located} / ${item.quotes_total} quotes located` : count(item.quotes_total, 'quote')) : '—'}</span>
              <CheckLine check={item.check} blocked={item.blocked}/>
            </td>
            <td>
              <span className={`status-text${item.deal_review?.edited_since ? ' tone-warning' : ''}`}>{item.compatible === false ? 'Historical · read only'
                : item.pending ? (item.workbook_count ? 'No current ledger' : 'No run yet') : item.deal_review ? reviewText(item.deal_review) : item.review_status || 'unreviewed'}</span>
              {reviewByline(item.deal_review) && <small>{reviewByline(item.deal_review)}</small>}
              {item.error && <small className="tone-error">{item.error}</small>}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>
    {hiddenCount > 0 && <Checkbox className="hidden-toggle deal-hidden-toggle" label={`Show hidden (${hiddenCount})`} checked={showHidden} onChange={(_, data) => setShowHidden(Boolean(data.checked))}/>}
    {filtered.length > 0 && <p className="table-footnote">A located quote was found in the filing. That does not show the coding is right.</p>}
    {!deals.length && <Empty>No deal ledgers are available yet.</Empty>}
    {deals.length > 0 && !rows.length && <Empty>Every deal is hidden.</Empty>}
    {rows.length > 0 && !filtered.length && <Empty>No deals match the current filter.</Empty>}
  </>;
}
