import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Button, Field, FluentProvider, Input, Menu, MenuItem, MenuList, MenuPopover, MenuTrigger, Select, Textarea } from '@fluentui/react-components';
import { ArrowLeftIcon, ArrowsClockwiseIcon, DotsThreeIcon, DownloadSimpleIcon, EyeIcon, EyeSlashIcon, FloppyDiskIcon, LockSimpleIcon, PlayIcon, XCircleIcon, XIcon } from '@phosphor-icons/react';
import Filing from './Filing';
import Comments from './Comments';
import AskAstra from './AskAstra';
import SplitPane from './SplitPane';
import TabScroller from './TabScroller';
import Overview from './Overview';
import ActivityPage from './Activity';
import WhatsNew from './WhatsNew';
import SettingsPage from './Settings';
import InstructionsPage from './Instructions.jsx';
import { ExtractDialog, RunBadge, RunsTab } from './Runs.jsx';
import AddDealDialog from './AddDeal';
import { compact, DealTab, EventsTab, PartiesTab, QuestionsTab, RoundsTab } from './Records';
import { ChangesTab, friendlyDate, HistoryTab, ReviewTab } from './Review';
import { Dot, Loading, Message } from './ui';
import { cockpitTheme } from './theme';
import { askAstra, commentAction, compareQuery, count, dealVisibility, jobAction, json, markSeen, markSeenOnLeave, saveDeal, sectionItems, setDealReview, text, versionAction } from './api';
import { countThreads, DEAL_KINDS, displayName, EDIT_KINDS, INSTRUCTION_KINDS, knownUser, RUN_KINDS, VERSION_KINDS } from './trace';
import { isActive, isImported, orderVersions, rebaseLines, versionOptionLabel } from './runs.js';
import { hiddenLine, REVIEW_STATUSES, reviewByline } from './deals';
import { exportLinks } from './downloads';
import './style.css';

const TABS = [
  ['events', 'Events'],
  ['ask', 'Ask Astra'],
  ['parties', 'Parties'],
  ['rounds', 'Rounds'],
  ['questions', 'Questions'],
  ['deal', 'Deal'],
  ['review', 'Review'],
  ['changes', 'Changes'],
  ['history', 'History'],
  ['runs', 'Runs'],
];
const EMPTY = { user: '', can_edit: false, csrf_token: '' };
const NO_FIELDS = new Set();
const JOB_POLL_MS = 5000;
const PAGES = { activity: '/activity', settings: '/settings', instructions: '/instructions' };

function routeFromLocation() {
  const match = location.pathname.match(/^\/deal\/([a-z0-9][a-z0-9-]*)\/?$/);
  if (match) return { slug: match[1], page: 'deal', version: new URLSearchParams(location.search).get('version') || 'working' };
  const page = Object.keys(PAGES).find(key => new RegExp(`^${PAGES[key]}/?$`).test(location.pathname));
  return { slug: null, page: page || 'overview' };
}
const dealPath = (slug, version, hash = '') =>
  `/deal/${slug}${version && version !== 'working' ? `?version=${encodeURIComponent(version)}` : ''}${hash}`;
const instructionsPath = id => `/instructions${id ? `?id=${encodeURIComponent(id)}` : ''}`;
function clone(value) { return structuredClone(value); }
function confirmLoss() { return window.confirm('You have unsaved edits. Discard them and leave this view?'); }
function failure(title, err) { return { title, detail: err?.message || text(err) }; }

let unsavedSerial = 0;
// Temporary id for an unsaved record; the server assigns the real id and remaps references to it on save.
function unsavedId() { return `new-${Date.now().toString(36)}-${++unsavedSerial}`; }

function mentions(value, id) {
  return value === id || (value !== null && typeof value === 'object' && Object.values(value).some(v => mentions(v, id)));
}
// The server remaps a temporary id only in operations after its insert, so a patch that references a
// record inserted after ops[index] cannot be merged into ops[index].
function refersToLaterInsert(ops, index, patch) {
  return ops.slice(index + 1).some(op => op.type === 'insert' && mentions(patch, op.client_id));
}

function findUpdateToExtend(ops, section, id, patch) {
  for (let i = ops.length - 1; i >= 0; i--) {
    const op = ops[i];
    if (op.type === 'review' && op.id === id) return null;
    if (op.type === 'update' && op.section === section && op.id === id) return refersToLaterInsert(ops, i, patch) ? null : op;
  }
  return null;
}

function App() {
  const [route, setRoute] = useState(routeFromLocation);
  const [deals, setDeals] = useState(null);
  const [deal, setDeal] = useState(null);
  const [filing, setFiling] = useState(null);
  const [session, setSession] = useState(EMPTY);
  const [loading, setLoading] = useState(false);
  const [versionLoading, setVersionLoading] = useState(false);
  const [filingLoading, setFilingLoading] = useState(false);
  const [error, setError] = useState(null);
  const [filingError, setFilingError] = useState('');
  const [saveState, setSaveState] = useState('');
  const [ops, setOps] = useState([]);
  const [reason, setReason] = useState('');
  const [selectedEventId, setSelectedEventId] = useState(null);
  const [selectedBySection, setSelectedBySection] = useState({});
  const [tab, setTab] = useState('events');
  const [version, setVersion] = useState('working');
  const [mobilePane, setMobilePane] = useState('workspace');
  const [filingScrollRequest, setFilingScrollRequest] = useState(0);
  const [filingSearch, setFilingSearch] = useState(null);
  const [historyData, setHistoryData] = useState(null);
  const [changesData, setChangesData] = useState(null);
  const [auxLoading, setAuxLoading] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [deletePrompt, setDeletePrompt] = useState(null);
  const [threads, setThreads] = useState(null);
  const [threadsError, setThreadsError] = useState('');
  const [news, setNews] = useState(null);
  const [focusThread, setFocusThread] = useState(null);
  const [focusRevision, setFocusRevision] = useState(null);
  const [jobs, setJobs] = useState(null);
  const [jobsError, setJobsError] = useState('');
  const [showHidden, setShowHidden] = useState(false);
  const [compare, setCompare] = useState(null);
  const [rebasePrompt, setRebasePrompt] = useState(null);
  const [extract, setExtract] = useState(null);
  const [addDeal, setAddDeal] = useState(false);
  const [versionBusy, setVersionBusy] = useState(false);
  const [hidePrompt, setHidePrompt] = useState(null);
  const [dealBusy, setDealBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [pageDirty, setPageDirty] = useState(false);

  const slugRef = useRef(null);
  const versionRef = useRef('working');
  const jobStates = useRef(new Map());
  const pendingRef = useRef(false);
  const extractAfterAdd = useRef(null);
  const sessionRef = useRef(session);
  const leaveMark = useRef(null);
  const leaving = useRef(null);
  const stepEventRef = useRef(null);
  const modalRef = useRef(null);
  const modalReturnFocus = useRef(null);
  const routeSerial = useRef(0);
  const loadedSlug = useRef(null);
  const reviewTouched = useRef(new Map());

  const dirty = ops.length > 0;
  const unsaved = dirty || pageDirty;
  const editable = Boolean(session.can_edit && deal?.workspace?.editable && saveState !== 'saving' && saveState !== 'staging' && !versionLoading);
  const slug = route.slug;
  const hasDeal = Boolean(deal);
  const modalOpen = Boolean(deletePrompt || rebasePrompt || extract || addDeal || hidePrompt);
  pendingRef.current = Boolean(deal?.pending);
  sessionRef.current = session;
  slugRef.current = slug;
  versionRef.current = version;

  useEffect(() => { json('/api/session').then(setSession).catch(err => setError(failure('Your session could not be loaded.', err))); }, []);
  useEffect(() => {
    const listener = event => { if (unsaved) { event.preventDefault(); event.returnValue = ''; } };
    window.addEventListener('beforeunload', listener);
    return () => window.removeEventListener('beforeunload', listener);
  }, [unsaved]);
  useEffect(() => {
    const listener = () => {
      if (saveState === 'saving' || (unsaved && !confirmLoss())) { history.pushState(null, '', slug ? dealPath(slug, version, selectedEventId ? `#row-${encodeURIComponent(selectedEventId)}` : '') : PAGES[route.page] || '/'); return; }
      setRoute(routeFromLocation());
    };
    window.addEventListener('popstate', listener);
    return () => window.removeEventListener('popstate', listener);
  }, [unsaved, slug, saveState, route.page, version, selectedEventId]);
  useEffect(() => {
    if (!hasDeal || modalOpen) return;
    const listener = event => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.target?.closest?.('[role="separator"]') || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target?.tagName || '')) return;
      if (event.key === 'j' || event.key === 'ArrowDown') { event.preventDefault(); stepEventRef.current?.(1); }
      if (event.key === 'k' || event.key === 'ArrowUp') { event.preventDefault(); stepEventRef.current?.(-1); }
    };
    window.addEventListener('keydown', listener);
    return () => window.removeEventListener('keydown', listener);
  }, [hasDeal, modalOpen]);
  useEffect(() => {
    if (!modalOpen) return;
    modalReturnFocus.current = document.activeElement;
    (modalRef.current?.querySelector('[data-autofocus]') || modalRef.current?.querySelector('button'))?.focus();
    const onKeyDown = event => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setDeletePrompt(null);
        setRebasePrompt(current => current?.busy ? current : null);
        setExtract(current => current?.busy ? current : null);
        setAddDeal(false);
        setHidePrompt(current => current?.busy ? current : null);
        return;
      }
      if (event.key !== 'Tab' || !modalRef.current) return;
      const focusables = [...modalRef.current.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href]')];
      if (!focusables.length) return;
      if (event.shiftKey && document.activeElement === focusables[0]) { event.preventDefault(); focusables.at(-1).focus(); }
      else if (!event.shiftKey && document.activeElement === focusables.at(-1)) { event.preventDefault(); focusables[0].focus(); }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => { window.removeEventListener('keydown', onKeyDown); modalReturnFocus.current?.focus?.(); };
  }, [modalOpen]);
  useEffect(() => { if (!ops.length) reviewTouched.current = new Map(); }, [ops.length]);

  const dirtyFields = useMemo(() => {
    const map = new Map();
    const add = (key, fields) => { if (!map.has(key)) map.set(key, new Set()); fields.forEach(field => map.get(key).add(field)); };
    for (const op of ops) {
      if (op.type === 'update_deal') add('deal', Object.keys(op.values || {}));
      if (op.type === 'update') add(`${op.section}|${op.id}`, Object.keys(op.values || {}));
      if (op.type === 'insert') add(`${op.section}|${op.client_id}`, Object.keys(op.values || {}));
    }
    return map;
  }, [ops]);
  const dirtyFor = useCallback((section, id) => dirtyFields.get(`${section}|${id}`) || NO_FIELDS, [dirtyFields]);
  const dirtyDeal = dirtyFields.get('deal') || NO_FIELDS;
  const reviewDirty = useCallback(id => (ops.some(op => op.type === 'review' && op.id === id) && reviewTouched.current.get(id)) || NO_FIELDS, [ops]);

  function navigate(path) {
    if (saveState === 'saving') return;
    if (unsaved && !confirmLoss()) return;
    history.pushState(null, '', path);
    setRoute(routeFromLocation());
  }

  const load = useCallback(async (currentSlug, currentVersion = 'working') => {
    const token = ++routeSerial.current;
    setFilingSearch(null);
    const sameDeal = Boolean(currentSlug) && loadedSlug.current === currentSlug;
    setError(null); setConflict(false); setOps([]); setReason(''); setSaveState(''); setHistoryData(null); setChangesData(null); setCompare(null); setRebasePrompt(null); setHidePrompt(null);
    if (sameDeal) setVersionLoading(true);
    else { setLoading(true); setDeal(null); loadedSlug.current = null; }
    try {
      if (!currentSlug) {
        await leaving.current;
        const list = await json('/api/deals');
        if (token === routeSerial.current) { setDeals(list); document.title = 'Ledger cockpit'; }
      } else {
        const data = await json(`/api/deal/${currentSlug}?version=${encodeURIComponent(currentVersion)}`);
        if (token !== routeSerial.current) return;
        loadedSlug.current = currentSlug;
        setDeal(data); setVersion(currentVersion); setTab('events');
        const hash = location.hash.match(/^#row-(.+)$/);
        const events = data.doc?.events || [];
        const target = hash && events.find(ev => ev.id === decodeURIComponent(hash[1]));
        const initial = target?.id || events[0]?.id || null;
        setSelectedEventId(initial);
        setSelectedBySection({
          events: initial,
          parties: data.doc?.parties?.[0]?.id || null,
          rounds: data.derived?.rounds?.[0]?.round_id || null,
          questions: data.doc?.questions?.[0]?.id || null,
        });
        document.title = `${data.name || currentSlug} · Ledger cockpit`;
        setFiling(null); setFilingLoading(true); setFilingError('');
        json(`/api/filing/${currentSlug}`)
          .then(source => { if (token === routeSerial.current) setFiling(source); })
          .catch(err => { if (token === routeSerial.current) setFilingError(err.message); })
          .finally(() => { if (token === routeSerial.current) setFilingLoading(false); });
      }
    } catch (err) {
      if (token === routeSerial.current) setError(failure(currentSlug ? 'This deal could not be loaded.' : 'The deal list could not be loaded.', err));
    } finally {
      if (token === routeSerial.current) { setLoading(false); setVersionLoading(false); }
    }
  }, []);
  useEffect(() => { load(slug, route.version || 'working'); }, [slug, route.page, route.version, load]);

  useEffect(() => {
    setThreads(null); setThreadsError(''); setFocusThread(null); setFocusRevision(null);
    if (!slug) return;
    let alive = true;
    json(`/api/deal/${slug}/comments`)
      .then(data => { if (alive) setThreads(data?.threads || []); })
      .catch(err => { if (alive) setThreadsError(err.message); });
    return () => { alive = false; };
  }, [slug]);

  useEffect(() => {
    setNews(null);
    if (!slug || !knownUser(session.user)) return;
    let alive = true;
    json(`/api/deal/${slug}/activity?limit=200`)
      .then(data => {
        const items = data?.items || [], unseen = items.filter(item => item.unseen);
        if (!alive || !unseen.length) return;
        setNews({ slug, items: unseen, previous: data.seen?.activity_id ?? 0, newest: items[0].id, status: 'pending', busy: false, error: '' });
        leaveMark.current = { slug, id: items[0].id };
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [slug, session.user]);

  useEffect(() => {
    if (!slug) return;
    const flush = () => {
      const pending = leaveMark.current;
      leaveMark.current = null;
      if (pending && sessionRef.current.csrf_token) leaving.current = markSeenOnLeave(pending.slug, sessionRef.current, pending.id);
    };
    window.addEventListener('pagehide', flush);
    return () => { window.removeEventListener('pagehide', flush); flush(); };
  }, [slug]);

  const baseId = deal?.workspace?.base_version || null;
  const compareFrom = compare?.from ?? baseId, compareTo = compare?.to ?? 'working';
  const compareDefault = compareFrom === baseId && compareTo === 'working';
  useEffect(() => {
    if (!slug || !deal || !['changes', 'history'].includes(tab)) return;
    let alive = true;
    setAuxLoading(true);
    json(tab === 'changes' && !compareDefault ? compareQuery(slug, compareFrom, compareTo) : `/api/deal/${slug}/${tab}`)
      .then(data => { if (alive) { if (tab === 'changes') setChangesData(data); else setHistoryData(data); } })
      .catch(err => { if (alive) setError(failure(tab === 'changes' ? 'Changes could not be loaded.' : 'History could not be loaded.', err)); })
      .finally(() => { if (alive) setAuxLoading(false); });
    return () => { alive = false; };
  }, [slug, deal?.workspace?.revision, tab, compareFrom, compareTo]);

  const refreshVersions = useCallback(async currentSlug => {
    try {
      const data = await json(`/api/deal/${currentSlug}?version=${encodeURIComponent(versionRef.current)}`);
      if (currentSlug !== slugRef.current || loadedSlug.current !== currentSlug) return;
      if (pendingRef.current && !data?.pending) { load(currentSlug); return; }
      setDeal(current => current && ({ ...current, versions: data?.versions || current.versions, workspace: { ...current.workspace, base_version: data?.workspace?.base_version ?? current.workspace?.base_version } }));
    } catch { /* next poll catches up */ }
  }, [load]);

  const applyJobs = useCallback((currentSlug, list) => {
    const previous = jobStates.current;
    const finished = list.some(job => job.state === 'completed' && previous.has(job.id) && previous.get(job.id) !== 'completed');
    jobStates.current = new Map(list.map(job => [job.id, job.state]));
    setJobs(list); setJobsError('');
    if (finished) refreshVersions(currentSlug);
  }, [refreshVersions]);

  const fetchJobs = useCallback(async currentSlug => {
    try {
      const data = await json(`/api/deal/${currentSlug}/jobs`);
      if (currentSlug === slugRef.current) applyJobs(currentSlug, Array.isArray(data?.jobs) ? data.jobs : []);
    } catch (err) {
      if (currentSlug === slugRef.current) setJobsError(err.message);
    }
  }, [applyJobs]);

  useEffect(() => {
    setJobs(null); setJobsError(''); setShowHidden(false); setExtract(null); jobStates.current = new Map();
    if (slug) fetchJobs(slug);
  }, [slug, fetchJobs]);

  useEffect(() => {
    if (deal && slug && extractAfterAdd.current === slug && loadedSlug.current === slug) { extractAfterAdd.current = null; openExtract(); }
  }, [deal, slug]);

  useEffect(() => { if (slug && tab === 'runs') fetchJobs(slug); }, [slug, tab, fetchJobs]);
  const jobsActive = Boolean(jobs?.some(isActive));
  useEffect(() => {
    if (!slug || !jobsActive) return;
    const timer = setInterval(() => fetchJobs(slug), JOB_POLL_MS);
    return () => clearInterval(timer);
  }, [slug, jobsActive, fetchJobs]);

  function selectEvent(id, fromFiling = false) {
    setSelectedEventId(id);
    setSelectedBySection(current => ({ ...current, events: id }));
    setTab('events');
    history.replaceState(null, '', dealPath(slug, version, id ? `#row-${encodeURIComponent(id)}` : ''));
    if (fromFiling) setMobilePane('workspace');
  }
  function selectSection(section, id) { setSelectedBySection(current => ({ ...current, [section]: id })); }
  function stepEvent(delta) {
    const events = deal?.doc?.events || [];
    if (!events.length) return;
    const index = events.findIndex(item => item.id === selectedEventId);
    const nextIdx = index < 0 ? 0 : Math.max(0, Math.min(events.length - 1, index + delta));
    selectEvent(events[nextIdx].id);
  }
  stepEventRef.current = stepEvent;
  function switchVersion(id) { navigate(dealPath(slug, id, location.hash)); }

  async function setSeen(status) {
    if (!news) return;
    leaveMark.current = null;
    setNews(current => ({ ...current, busy: true, error: '' }));
    try {
      const result = await markSeen(slug, session, status === 'read' ? news.newest : news.previous);
      if (result?.seen !== undefined) setDeal(current => current && ({ ...current, seen: result.seen }));
      setNews(current => ({ ...current, status, busy: false }));
    } catch (err) {
      setNews(current => ({ ...current, busy: false, error: `${status === 'read' ? 'Marking as read' : 'Marking unread'} failed: ${err.message}` }));
    }
  }
  function openRevision(revision) {
    if (revision == null) return;
    if (deal?.workbooks?.some(book => book.revisions.includes(revision))) return openRuns();
    setTab('history'); setFocusRevision({ revision, nonce: Date.now() }); setMobilePane('workspace');
  }
  function openThread(target, threadId) {
    setFocusThread({ threadId, nonce: Date.now() });
    const sec = target?.sheet;
    if (target?.kind === 'row' && sec && sectionItems(deal, sec).some(item => item.id === target.uid)) {
      if (sec === 'events') selectEvent(target.uid);
      else if (sec === 'processes') setTab('deal');
      else { selectSection(sec, target.uid); setTab(sec); }
    } else {
      setTab('review');
    }
    setMobilePane('workspace');
  }
  function openRuns() { setTab('runs'); setMobilePane('workspace'); }
  function openActivityItem(item) {
    if (DEAL_KINDS.has(item.kind)) return;
    if (INSTRUCTION_KINDS.has(item.kind)) navigate(instructionsPath(item.instruction_id));
    else if (EDIT_KINDS.has(item.kind)) openRevision(item.revision);
    else if (RUN_KINDS.has(item.kind) || VERSION_KINDS.has(item.kind)) {
      if (item.kind !== 'extraction_failed' && item.version_id && deal?.versions?.some(v => v.id === item.version_id)) switchVersion(item.version_id);
      else openRuns();
    } else openThread(item.target, item.thread_id);
  }
  function refreshThreads() {
    json(`/api/deal/${slug}/comments`).then(data => { if (slugRef.current === slug) setThreads(data?.threads || []); }).catch(() => {});
  }
  async function postComment(action) {
    const data = await commentAction(slug, session, action);
    setThreads(data?.threads || []);
  }

  async function openExtract() {
    setExtract({ account: null, accountError: '', instructions: null, instructionsError: '', busy: false, error: '' });
    json('/api/instructions')
      .then(data => setExtract(current => current && { ...current, instructions: data || { items: [] } }))
      .catch(err => setExtract(current => current && { ...current, instructionsError: err.message }));
    try {
      const account = await json('/api/account');
      setExtract(current => current && { ...current, account: account || {} });
    } catch (err) {
      setExtract(current => current && { ...current, accountError: err.message });
    }
  }
  async function startExtract(params) {
    setExtract(current => ({ ...current, busy: true, error: '' }));
    try {
      const data = await jobAction(slug, session, { action: 'extract', ...params });
      applyJobs(slug, Array.isArray(data?.jobs) ? data.jobs : []);
      setExtract(null); openRuns();
    } catch (err) {
      setExtract(current => current && { ...current, busy: false, error: `The extraction could not be started: ${err.message}` });
    }
  }
  async function cancelJob(job) {
    if (!window.confirm('Cancel this extraction run? Its receipts are kept, but no version is made.')) return;
    try {
      const data = await jobAction(slug, session, { action: 'cancel', job_id: job.id });
      applyJobs(slug, Array.isArray(data?.jobs) ? data.jobs : []);
    } catch (err) {
      setError(failure('The run could not be cancelled.', err));
    }
  }
  async function setVersionHidden(item, hide) {
    setVersionBusy(true); setError(null);
    try {
      await versionAction(slug, session, { action: hide ? 'hide' : 'unhide', version_id: item.id });
      await refreshVersions(slug);
    } catch (err) {
      setError(failure(hide ? 'The version could not be hidden.' : 'The version could not be unhidden.', err));
    } finally {
      setVersionBusy(false);
    }
  }
  async function hideDeal() {
    if (!hidePrompt || hidePrompt.busy) return;
    setHidePrompt(current => ({ ...current, busy: true, error: '' }));
    try {
      const result = await dealVisibility(slug, session, 'hide');
      setDeal(current => current && { ...current, ...result });
      setHidePrompt(null);
    } catch (err) {
      setHidePrompt(current => current && { ...current, busy: false, error: `The deal could not be hidden: ${err.message}` });
    }
  }
  async function unhideDeal() {
    setDealBusy(true); setError(null);
    try {
      const result = await dealVisibility(slug, session, 'unhide');
      setDeal(current => current && { ...current, ...result });
    } catch (err) {
      setError(failure('The deal could not be unhidden.', err));
    } finally {
      setDealBusy(false);
    }
  }
  async function changeReview(status) {
    setReviewBusy(true); setError(null);
    try {
      const result = await setDealReview(slug, session, status, deal.workspace);
      setDeal(current => current && { ...current, deal_review: result.deal_review });
    } catch (err) {
      setError(failure('The review status could not be saved.', err));
    } finally {
      setReviewBusy(false);
    }
  }
  async function unhideListed(listedSlug) {
    setError(null);
    try {
      await dealVisibility(listedSlug, session, 'unhide');
      setDeals(await json('/api/deals'));
    } catch (err) {
      setError(failure('The deal could not be unhidden.', err));
    }
  }
  function openRebase(item) {
    setRebasePrompt({ version: item, reason: '', busy: false, error: '', preview: null, previewError: '' });
    json(`/api/deal/${encodeURIComponent(slug)}/rebase?to=${encodeURIComponent(item.id)}`)
      .then(preview => setRebasePrompt(current => current?.version.id === item.id ? { ...current, preview } : current))
      .catch(err => setRebasePrompt(current => current?.version.id === item.id ? { ...current, previewError: err.message } : current));
  }
  async function rebase() {
    const reasonText = rebasePrompt?.reason.trim();
    if (!reasonText || rebasePrompt.busy) return;
    setRebasePrompt(current => ({ ...current, busy: true, error: '' }));
    try {
      await saveDeal(slug, session, { revision: deal.workspace.revision, base_sha256: deal.workspace.base_sha256, reason: reasonText, operations: [{ type: 'rebase', target_version: rebasePrompt.version.id }] });
      setRebasePrompt(null);
      switchVersion('working');
      refreshThreads();
    } catch (err) {
      const detail = err.status === 409 ? `Another editor saved a newer revision, or this version cannot be the base (${err.message}).` : err.message;
      setRebasePrompt(current => current && { ...current, busy: false, error: detail });
    }
  }

  function clearReviewedLocal(rowReview, ids) {
    if (!rowReview) return rowReview;
    let next = rowReview;
    for (const id of ids) {
      if (next[id]?.status === 'reviewed') {
        if (next === rowReview) next = { ...rowReview };
        delete next[id];
      }
    }
    return next;
  }

  function editDeal(patch) {
    if (!editable) return;
    setDeal(current => {
      if (!current?.doc) return current;
      const nextDeal = { ...(current.doc.deal || {}), ...patch };
      for (const [k, v] of Object.entries(nextDeal)) if (v === null) delete nextDeal[k];
      return { ...current, doc: { ...current.doc, deal: nextDeal } };
    });
    setOps(previous => {
      const last = previous.at(-1);
      if (last?.type === 'update_deal') {
        return [...previous.slice(0, -1), { ...last, values: { ...last.values, ...patch } }];
      }
      return [...previous, { type: 'update_deal', values: { ...patch } }];
    });
    setSaveState('');
  }

  function editEntity(section, id, patch) {
    if (!editable) return;
    setDeal(current => {
      if (!current?.doc) return current;
      const list = Array.isArray(current.doc[section]) ? current.doc[section].slice() : [];
      const idx = list.findIndex(item => item.id === id);
      if (idx < 0) return current;
      const nextItem = { ...list[idx], ...patch };
      for (const [k, v] of Object.entries(nextItem)) if (v === null) delete nextItem[k];
      list[idx] = nextItem;
      return { ...current, doc: { ...current.doc, [section]: list }, row_review: clearReviewedLocal(current.row_review, [id]) };
    });
    setOps(previous => {
      const insertIdx = previous.findIndex(op => op.type === 'insert' && op.section === section && op.client_id === id);
      if (insertIdx >= 0 && !refersToLaterInsert(previous, insertIdx, patch)
        && !previous.slice(insertIdx + 1).some(op => op.type === 'update' && op.id === id)) {
        const next = previous.slice();
        next[insertIdx] = { ...previous[insertIdx], values: { ...previous[insertIdx].values, ...patch } };
        return next.filter(op => !(op.type === 'review' && op.id === id && op.status === 'reviewed'));
      }
      const existing = findUpdateToExtend(previous, section, id, patch);
      if (existing) {
        return previous.map(op => op === existing ? { ...op, values: { ...op.values, ...patch } } : op);
      }
      return [...previous, { type: 'update', section, id, values: { ...patch } }];
    });
    setSaveState('');
  }

  function addEntity(section, cloneId = null) {
    if (!editable || !deal?.doc) return;
    const list = sectionItems(deal, section);
    const selected = list.find(item => item.id === (cloneId || (section === 'events' ? selectedEventId : selectedBySection[section])));
    const afterId = selected?.id || list.at(-1)?.id || null;
    const newId = unsavedId();
    let values;
    if (cloneId && selected) {
      values = clone(selected);
      delete values.id;
      if (section === 'events') delete values.count;
    } else if (section === 'events') {
      const defaultProc = deal.doc.processes?.[0]?.id || 'p1';
      values = { process_id: selected?.process_id || defaultProc, stage: 'pre', party_id: 'target', event_type: 'other_material_event', material_kind: 'other', date: '', quote: '', page: '' };
    } else if (section === 'parties') {
      values = { name: '', role: 'bidder', bidder_type: 'unknown' };
    } else if (section === 'processes') {
      const maxNum = list.reduce((m, p) => Math.max(m, Number(p.process_num) || 0), 0);
      values = { process_num: maxNum + 1, ...(maxNum >= 1 ? { restart_basis: 'reported_termination' } : {}) };
    } else {
      values = { kind: 'substantive', question: '', recommended_answer: '', rationale: '', pages: [], impact: '' };
    }
    setDeal(current => {
      const next = clone(current);
      if (!Array.isArray(next.doc[section])) next.doc[section] = [];
      const arr = next.doc[section];
      const idx = arr.findIndex(item => item.id === afterId);
      arr.splice(idx >= 0 ? idx + 1 : arr.length, 0, { id: newId, ...values });
      return next;
    });
    setOps(previous => [...previous, { type: 'insert', section, after_id: afterId, client_id: newId, values: clone(values) }]);
    selectSection(section, newId);
    if (section === 'events') setSelectedEventId(newId);
    setSaveState('');
  }

  function moveEntity(section, id, direction) {
    if (!editable || !deal?.doc) return;
    const list = sectionItems(deal, section);
    const index = list.findIndex(item => item.id === id);
    const nextIndex = index + direction;
    if (index < 0 || nextIndex < 0 || nextIndex >= list.length) return;
    const afterId = direction < 0 ? list[index - 2]?.id || null : list[index + 1].id;
    setDeal(current => {
      const next = clone(current);
      const arr = next.doc[section];
      const [row] = arr.splice(index, 1);
      arr.splice(nextIndex, 0, row);
      return next;
    });
    setOps(previous => [...previous, { type: 'move', section, id, after_id: afterId }]);
    setSaveState('');
  }

  function requestDelete(section, id) {
    const item = sectionItems(deal, section).find(x => x.id === id);
    if (!item || !editable) return;
    const label = section === 'events' ? compact(deal.choices?.event_type_labels?.[item.event_type] || item.event_type, 50)
      : section === 'parties' ? item.name || id
      : section === 'processes' ? `Process ${item.process_num}`
      : compact(item.question || id, 60);
    setDeletePrompt({ section, id, label });
  }

  function confirmDelete() {
    if (!deletePrompt) return;
    const { section, id } = deletePrompt;
    setDeal(current => {
      const next = clone(current);
      const arr = next.doc[section] || [];
      const idx = arr.findIndex(item => item.id === id);
      if (idx >= 0) arr.splice(idx, 1);
      return next;
    });
    setOps(previous => {
      const inserted = previous.find(op => op.type === 'insert' && op.section === section && op.client_id === id);
      const filtered = previous.filter(op => !((op.section === section && op.id === id && ['update', 'move'].includes(op.type)) || (op.type === 'review' && op.id === id)));
      if (inserted) {
        const pred = inserted.after_id;
        return filtered.filter(op => op !== inserted)
          .map(op => op.section === section && op.after_id === id ? { ...op, after_id: pred } : op);
      }
      return [...filtered, { type: 'delete', section, id }];
    });
    const left = sectionItems(deal, section).filter(item => item.id !== id);
    selectSection(section, left[0]?.id || null);
    if (section === 'events') setSelectedEventId(left[0]?.id || null);
    setDeletePrompt(null);
    setSaveState('');
  }

  function setReview(id, status) {
    const previous = deal.row_review?.[id] || { status: 'unreviewed' };
    const touched = new Set(reviewTouched.current.get(id) || []);
    if ((previous.status || 'unreviewed') !== status) touched.add('status');
    reviewTouched.current.set(id, touched);
    setDeal(current => {
      const next = clone(current);
      next.row_review = { ...next.row_review, [id]: { ...(next.row_review?.[id] || {}), status } };
      return next;
    });
    setOps(previousOps => [
      ...previousOps.filter(op => !(op.type === 'review' && op.id === id)),
      { type: 'review', id, status },
    ]);
    setSaveState('');
  }

  async function editProposal(proposal) {
    if (dirty || !editable || conflict) return;
    const token = routeSerial.current;
    const operations = proposal.operations.map(op => op.type === 'insert' && !op.client_id ? { ...op, client_id: unsavedId() } : op);
    setSaveState('staging'); setError(null);
    try {
      const draft = await askAstra(slug, session, { ...proposal, operations, action: 'preview', draft: true });
      if (token !== routeSerial.current) return;
      setDeal(current => ({ ...current, doc: draft.doc, row_review: draft.row_review }));
      setOps(operations); setReason(proposal.reason);
      const first = operations.find(op => op.type !== 'delete') || operations[0];
      const id = first.client_id || first.id;
      const section = first.section;
      if (section === 'events') selectEvent(draft.doc.events.find(e => e.id === id)?.id || draft.doc.events[0]?.id || null);
      else if (section === 'parties' || section === 'questions') {
        selectSection(section, draft.doc[section]?.find(item => item.id === id)?.id || draft.doc[section]?.[0]?.id);
        setTab(section);
      } else setTab('deal');
    } catch (err) {
      if (token === routeSerial.current) setError(failure('Could not open the proposal. Check the saved revision.', err));
    } finally {
      if (token === routeSerial.current) setSaveState('');
    }
  }

  async function save(proposal = null) {
    if ((proposal ? dirty : !dirty) || !editable || saveState === 'saving' || conflict) return;
    setSaveState('saving'); setError(null);
    const snapshot = proposal || deal.workspace;
    try {
      const result = await saveDeal(slug, session, {
        revision: snapshot.revision,
        base_sha256: snapshot.base_sha256,
        derive_version: deal.derived.derive_version,
        proposal_id: proposal?.proposal_id,
        reason: proposal?.reason || reason.trim() || 'Cockpit edit',
        operations: proposal?.operations || ops,
      });
      setDeal(result); setOps([]); setReason(''); setSaveState('saved'); setConflict(false); setChangesData(null); setHistoryData(null);
      // The response does not return the client_id mapping; ops replay in order, so a saved insert keeps its list position.
      const savedId = (section, id) => text(id).startsWith('new-')
        ? sectionItems(result, section)[sectionItems(deal, section).findIndex(item => item.id === id)]?.id ?? null
        : id;
      setSelectedBySection(current => Object.fromEntries(Object.entries(current).map(([section, id]) => [section, savedId(section, id)])));
      const events = result.doc?.events || [];
      const eventId = savedId('events', selectedEventId);
      if (selectedEventId) setSelectedEventId(events.some(ev => ev.id === eventId) ? eventId : events[0]?.id || null);
      return result.workspace.revision;
    } catch (err) {
      const message = proposal ? 'The working copy changed. Reload the deal and ask again.' : 'Another editor saved a newer revision. Your unsaved edits remain in this browser.';
      setError(err.status === 409 ? failure(message, err) : failure('Your changes could not be saved.', err));
      setConflict(err.status === 409); setSaveState('error');
    }
  }

  function downloadDraft() {
    const draft = { deal: slug, based_on_revision: deal.workspace.revision, base_sha256: deal.workspace.base_sha256, reason, operations: ops };
    const url = URL.createObjectURL(new Blob([JSON.stringify(draft, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a'); link.href = url; link.download = `${slug}-unsaved-edits.json`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function discardAndReload() { if (confirmLoss()) load(slug, 'working'); }

  async function restore(revision) {
    if (!editable) return;
    if (dirty && !confirmLoss()) return;
    if (!window.confirm(`Restore revision ${revision} as a new working revision? The current version remains in history.`)) return;
    setError(null); setSaveState('saving');
    try {
      const result = await saveDeal(slug, session, {
        revision: deal.workspace.revision,
        base_sha256: deal.workspace.base_sha256,
        reason: `Restore revision ${revision}`,
        operations: [{ type: 'restore', target_revision: revision }],
      });
      setDeal(result); setOps([]); setHistoryData(null); setChangesData(null); setSaveState('saved'); refreshThreads();
      const events = result.doc?.events || [];
      setSelectedEventId(events.some(ev => ev.id === selectedEventId) ? selectedEventId : events[0]?.id || null);
      setSelectedBySection({});
    } catch (err) {
      setError(err.status === 409 ? failure('Another editor saved a newer revision. Your unsaved edits remain in this browser.', err) : failure('The revision could not be restored.', err));
      setConflict(err.status === 409); setSaveState('error');
    }
  }

  // Selection from filing sets quote and page separately on the selected event.
  function chooseQuote(selection) {
    if (!editable) return;
    const ev = (deal?.doc?.events || []).find(item => item.id === selectedEventId);
    if (!ev) { setError({ title: 'Select an event before using filing text.' }); return; }
    const quote = selection.quote.replace(/\s+/g, ' ').trim();
    const patch = { quote };
    if (selection.page) patch.page = selection.page;
    editEntity('events', ev.id, patch);
    setMobilePane('workspace');
  }
  function showEventEvidence(id) { selectEvent(id); setFilingScrollRequest(v => v + 1); setMobilePane('filing'); }
  function openQuestion(id) { selectSection('questions', id); setTab('questions'); setMobilePane('workspace'); }

  if (!slug) {
    const activity = route.page === 'activity', settings = route.page === 'settings', instructions = route.page === 'instructions';
    return <>
      <Header onNavigate={navigate} session={session} page={route.page}/>
      <main className="overview-wrap">
        {loading && route.page === 'overview' && <Loading label="Loading deals"/>}
        {error && !settings && !instructions && <Message type="error" title={error.title} detail={error.detail}/>}
        {settings ? <SettingsPage session={session}/>
          : instructions ? <InstructionsPage session={session} onDirtyChange={setPageDirty}/>
          : activity ? <ActivityPage deals={deals} onOpenDeal={(s, v) => navigate(dealPath(s, v))} onOpenInstructions={id => navigate(instructionsPath(id))}/>
          : deals && <Overview deals={deals} onOpen={s => navigate(dealPath(s))} onAdd={session.can_edit && knownUser(session.user) ? () => setAddDeal(true) : null}
            onUnhide={session.can_edit && knownUser(session.user) ? unhideListed : null}/>}
      </main>
      {addDeal && <AddDealDialog session={session} dialogRef={modalRef} onClose={() => setAddDeal(false)}
        onOpen={s => { setAddDeal(false); navigate(dealPath(s)); }}
        onAdded={(s, extractNow) => { setAddDeal(false); extractAfterAdd.current = extractNow ? s : null; navigate(dealPath(s)); }}/>}
    </>;
  }

  const baseLabel = deal?.versions?.find(item => item.id === deal.workspace?.base_version)?.label || deal?.workspace?.base_version || 'base';
  const orderedVersions = orderVersions(deal?.versions, { baseId, showHidden, selected: version });
  const allVersions = orderVersions(deal?.versions, { baseId, showHidden: true });
  const compareState = deal && {
    from: compareFrom, to: compareTo, isDefault: compareDefault,
    options: [...allVersions.working, ...allVersions.originals].map(item => ({ id: item.id, label: item.id === 'working' ? 'Working copy' : versionOptionLabel(item) }))
      .concat((deal.workspace?.prior_revisions || []).map(n => ({ id: `rev:${n}`, label: `Revision ${n} · read only` }))),
  };
  const shownVersion = orderedVersions.originals.find(item => item.id === version);
  const canRun = Boolean(session.can_edit && knownUser(session.user));
  const exportLink = exportLinks(slug, version);
  const dealMenu = canRun && !deal?.hidden && <Menu positioning="below-end">
    <MenuTrigger disableButtonEnhancement>
      <Button appearance="subtle" className="icon-button deal-menu" aria-label="More deal actions" title="More deal actions" icon={<DotsThreeIcon size={16} weight="bold"/>}/>
    </MenuTrigger>
    <MenuPopover>
      <MenuList>
        <MenuItem icon={<EyeSlashIcon size={16}/>} onClick={() => setHidePrompt({ busy: false, error: '' })}>Hide deal…</MenuItem>
      </MenuList>
    </MenuPopover>
  </Menu>;

  const lastSaved = deal?.workspace?.updated_by ? `Last saved by ${deal.workspace.updated_by}${deal.workspace.updated_at ? ` · ${friendlyDate(deal.workspace.updated_at)}` : ''}` : '';
  const immutable = deal?.workspace?.selected_version !== 'working';
  const versionActions = Boolean(canRun && immutable && shownVersion && !shownVersion.is_base && !versionLoading);
  const pendingLabel = deal?.workbooks?.length ? 'Excel archive' : 'No extraction yet';
  const sublineParts = deal?.pending ? [deal.filing?.form_type, deal.filing?.date_filed, pendingLabel]
    : deal ? [deal.filing?.form_type, deal.filing?.date_filed, ...(immutable
      ? ['Original extraction, read only']
      : [`Working copy from ${baseLabel}`, `Revision ${deal.workspace?.revision}`])] : [];
  const showDock = dirty && session.can_edit && deal?.workspace?.editable;
  const staged = ops.length;
  const workState = versionLoading ? { tone: 'muted', label: 'Loading version' }
    : dirty
    ? { tone: 'warning', label: `${staged} unsaved ${count(staged, 'change').split(' ').slice(1).join(' ')}` }
    : saveState === 'saved' ? { tone: 'success', label: 'Saved' }
    : editable ? { tone: 'muted', label: 'No unsaved edits' }
    : { tone: 'muted', label: 'Read only version' };
  const trace = deal && {
    user: session.user, threads, threadsError, focus: focusThread, post: postComment, onOpenRevision: openRevision,
    canComment: Boolean(session.can_edit && knownUser(session.user) && !immutable && !versionLoading && threads && !threadsError),
    counts: threads ? countThreads(threads) : deal.thread_counts || {},
    authors: deal.field_authors || {}, seenRevision: deal.seen?.revision,
  };
  const blockFlags = (deal?.derived?.audit_flags || []).filter(flag => text(flag.code).startsWith('block.'));
  const blockCodes = [...new Set(blockFlags.map(f => f.code))];

  return <>
    <Header onNavigate={navigate} session={session} page={route.page}/>
    <main className="deal-shell">
      {loading && <Loading label={`Loading ${slug}`}/>}
      {error && <Message type={conflict ? 'warning' : 'error'} title={error.title} detail={error.detail}>
        {conflict && !dirty && <Button appearance="secondary" onClick={() => load(slug)}>Load latest revision</Button>}
        {conflict && dirty && <span className="message-actions">
          <Button appearance="secondary" onClick={downloadDraft}>Download staged edits</Button>
          <Button appearance="secondary" onClick={discardAndReload}>Discard edits and load latest</Button>
        </span>}
        {!deal && !loading && <span className="message-actions">
          <Button appearance="subtle" className="link-button" icon={<ArrowLeftIcon size={16}/>} onClick={() => navigate('/')}>All deals</Button>
        </span>}
      </Message>}
      {deal && <>
        <header className="deal-toolbar">
          <div className="deal-identity">
            <Button appearance="subtle" className="back-link" icon={<ArrowLeftIcon size={16}/>} onClick={() => navigate('/')}>All deals</Button>
            <h1>{deal.name || deal.doc?.deal?.target_name || slug}</h1>
            <div className="deal-subline mono">
              {sublineParts.map((part, i) => <React.Fragment key={i}>{i > 0 && ' '}<span>{i > 0 && '· '}{part}</span></React.Fragment>)}
            </div>
          </div>
          <div className="toolbar-actions">
            {deal.pending ? <>
              <RunBadge jobs={jobs} onOpen={openRuns}/>
              {canRun && !deal.hidden && <Button appearance="primary" className="extract-button" icon={<PlayIcon size={16}/>} onClick={openExtract}>Extract</Button>}
              {dealMenu}
            </> : <>
              <label className="version-control">
                <span>Version</span>
                {immutable && <LockSimpleIcon size={14} className="tone-muted" aria-hidden="true"/>}
                <Select aria-label="Version" title={immutable ? 'Read only version' : undefined} value={version} onChange={(_, data) => switchVersion(data.value)} disabled={saveState === 'saving'}>
                  {orderedVersions.working.map(item => <option value={item.id} key={item.id}>{versionOptionLabel(item)}</option>)}
                  {orderedVersions.originals.length > 0 && <optgroup label="Originals · read only">
                    {orderedVersions.originals.map(item => <option value={item.id} key={item.id}>{versionOptionLabel(item)}</option>)}
                  </optgroup>}
                </Select>
              </label>
              {!immutable && deal.deal_review && <label className="version-control review-control" title={dirty ? 'Save or discard your edits before changing the review status' : reviewByline(deal.deal_review) || undefined}>
                <span>Review</span>
                <Select aria-label="Review status" value={deal.deal_review.status} onChange={(_, data) => changeReview(data.value)}
                  disabled={!canRun || !deal.workspace?.editable || dirty || reviewBusy || versionLoading || saveState === 'saving'}>
                  {REVIEW_STATUSES.map(([value, label]) => <option value={value} key={value} disabled={value === 'reviewed' && !deal.workspace.review_sha256}>{label}</option>)}
                </Select>
                {deal.deal_review.edited_since && <span className="tone-warning">Changed since review</span>}
              </label>}
              {versionActions && deal.compatible !== false && !shownVersion.hidden && <Button appearance="secondary" icon={<ArrowsClockwiseIcon size={16}/>} disabled={versionBusy} onClick={() => openRebase(shownVersion)}>Use as working-copy base…</Button>}
              {versionActions && isImported(shownVersion) && <Button appearance="secondary" icon={shownVersion.hidden ? <EyeIcon size={16}/> : <EyeSlashIcon size={16}/>} disabled={versionBusy} onClick={() => setVersionHidden(shownVersion, !shownVersion.hidden)}>{shownVersion.hidden ? 'Unhide' : 'Hide'}</Button>}
              <RunBadge jobs={jobs} onOpen={openRuns}/>
              {canRun && !deal.hidden && <Button appearance="secondary" className="extract-button" icon={<PlayIcon size={16}/>} onClick={openExtract}>Extract</Button>}
              <span className="export-group">
                <Button as="a" appearance="secondary" className="export-button" href={exportLink.json.href} title={exportLink.json.title} download icon={<DownloadSimpleIcon size={16}/>}>Download JSON</Button>
                {deal.compatible !== false && !deal.derived?.error && <Button as="a" appearance="secondary" className="export-button" href={exportLink.xlsx.href} title={exportLink.xlsx.title} download icon={<DownloadSimpleIcon size={16}/>}>Download Excel</Button>}
              </span>
              <div className="save-line">
                <span className={`work-state ${dirty ? 'unsaved' : ''}`} aria-live="polite" title={lastSaved || undefined}><Dot tone={workState.tone}/>{workState.label}</span>
                {saveState === 'saved' && <span className="save-feedback">Revision saved</span>}
              </div>
              <Button appearance="primary" className="save-button" icon={<FloppyDiskIcon size={16}/>} disabled={!dirty || !editable || saveState === 'saving' || conflict} onClick={() => save()}>{saveState === 'saving' ? 'Saving…' : 'Save changes'}</Button>
              {dealMenu}
            </>}
          </div>
        </header>

        {!deal.pending && deal.compatible === false && <Message type="info"
          title="Read-only version"
          detail="This version’s original guide or schema could not be matched to the current format. Download the original JSON or select a compatible version."/>}
        {deal.blocked && !deal.pending && <div className="block-banner" role="alert">
          <XCircleIcon size={18} aria-hidden="true"/>
          <span className="block-banner-text">
            <strong>Excluded from the research store.</strong>{' '}
            {deal.derived?.error
              ? <span className="mono">{deal.derived.error}</span>
              : <span className="mono">{[deal.check?.errors && count(deal.check.errors, 'validation error'), ...blockCodes].filter(Boolean).join(' · ') || 'Check the source quotes.'}</span>}
          </span>
          <Button appearance="secondary" onClick={() => { setTab('review'); setMobilePane('workspace'); }}>Inspect blockers</Button>
        </div>}

        {deal.workspace?.provenance_warning && <Message type="warning"
          title="This version uses an earlier guide or schema."
          detail="You can draft edits in a working copy. Approval and release require the current guide and schema."/>}
        {!immutable && deal.deal_review?.outdated && <Message type="warning"
          title="This deal needs another review."
          detail="The earlier approval could not be verified against the current evidence and calculations."/>}
        {deal.hidden && <Message type="info" className="hidden-banner" title={<>{hiddenLine(deal)}{canRun && <><span aria-hidden="true">·</span>
          <Button appearance="subtle" className="link-button" icon={<EyeIcon size={16}/>} disabled={dealBusy} onClick={unhideDeal}>Unhide</Button></>}</>}/>}

        <div className="mobile-switch" role="group" aria-label="Visible pane">
          <Button appearance={mobilePane === 'filing' ? 'primary' : 'secondary'} aria-pressed={mobilePane === 'filing'} onClick={() => setMobilePane('filing')}>Filing</Button>
          <Button appearance={mobilePane === 'workspace' ? 'primary' : 'secondary'} aria-pressed={mobilePane === 'workspace'} onClick={() => setMobilePane('workspace')}>Workspace</Button>
        </div>
        <SplitPane className="workbench" name="Filing and workspace" storageKey="workbench" collapsible defaultSize={width => width * 0.47} minStart={280} minEnd={400}>
          <div className={`filing-column ${mobilePane === 'filing' ? 'mobile-active' : ''}`}>
            <Filing filing={filing} loading={filingLoading} error={filingError} deal={deal} selectedId={selectedEventId} scrollRequest={filingScrollRequest} searchRequest={filingSearch} onSelectEvent={selectEvent} onQuoteSelection={editable ? chooseQuote : null}/>
          </div>
          {deal.pending ? <section className={`workspace-column ${mobilePane === 'workspace' ? 'mobile-active' : ''}`} aria-label="Deal workspace">
            <div className="workspace-scroll">
              <div className="pending-intro paper-column">
                <h2>{pendingLabel}</h2>
                <p>{deal.workbooks?.length > 0 && 'Earlier workbooks are available below for audit. '}{canRun && 'Choose Extract to start a new reading. '}The first successful reading opens here as an unreviewed working copy.</p>
                <p className="mono pending-source">{deal.added ? <>{`Added by ${displayName(deal.added.added_by)}`}{deal.added.added_at ? ` · ${friendlyDate(deal.added.added_at)}` : ''}{` · ${deal.added.source_kind === 'seed' ? `seed row ${deal.added.seed_deal}` : 'pasted link'}`}{deal.added.document ? ` · ${deal.added.document}` : ''}
                  {deal.added.index_url && <> · <a href={deal.added.index_url} target="_blank" rel="noreferrer">EDGAR index</a></>}</> : <>Repository filing{deal.filing?.file ? ` · ${deal.filing.file}` : ''}</>}</p>
              </div>
              <RunsTab jobs={jobs} error={jobsError} loading={!jobs && !jobsError} canCancel={canRun} onCancel={cancelJob} onOpenVersion={switchVersion} deal={deal}
                showHidden={showHidden} onShowHidden={setShowHidden}/>
              {(threads?.length > 0 || threadsError) && <div className="discussion paper-column">
                <Comments trace={{ ...trace, canComment: false }} target={{ kind: 'deal' }} heading="Earlier discussion"/>
              </div>}
            </div>
          </section> : <section className={`workspace-column ${mobilePane === 'workspace' ? 'mobile-active' : ''} ${showDock ? 'has-dock' : ''}`} aria-label="Deal workspace">
            {news?.slug === slug && <WhatsNew news={news} onMarkRead={() => setSeen('read')} onMarkUnread={() => setSeen('unread')} onOpenItem={openActivityItem}/>}
            <TabScroller activeTab={tab}>
              {TABS.map(([key, label]) => {
                const tabCount = key === 'rounds' ? (deal.derived?.rounds || []).length
                  : ['events', 'parties', 'questions'].includes(key) ? sectionItems(deal, key).length
                  : key === 'runs' && jobsActive ? jobs.filter(isActive).length
                  : null;
                return <button key={key} id={`tab-${key}`} role="tab" aria-selected={tab === key} aria-controls="workspace-panel" tabIndex={tab === key ? 0 : -1} className={tab === key ? 'active' : ''} onClick={() => setTab(key)}>
                  {label}{tabCount != null && <span className="tab-count mono">{tabCount}</span>}
                </button>;
              })}
            </TabScroller>
            <div id="workspace-panel" className={`workspace-scroll ${['events', 'parties', 'rounds', 'questions'].includes(tab) ? 'editor-scroll' : ''}`} role="tabpanel" aria-labelledby={`tab-${tab}`}>
              {versionLoading && <Loading label="Loading version"/>}
              {!versionLoading && <>
                <AskAstra key={slug} active={tab === 'ask'} deal={deal} selectedId={selectedEventId} session={session}
                  editable={editable && !conflict} operations={ops} onSave={save} onEdit={editProposal} onJumpEvent={selectEvent}
                  onQuote={quote => { setFilingSearch(quote); setMobilePane('filing'); }}
                  onSettings={() => navigate('/settings')} onWorking={() => switchVersion('working')} onReload={() => load(slug)}/>
                {tab === 'events' && <EventsTab deal={deal} selectedId={selectedEventId} onSelect={selectEvent} onShowFiling={showEventEvidence} onOpenQuestion={openQuestion} onStep={stepEvent} onAdd={addEntity} onMove={moveEntity} onDelete={requestDelete} onEdit={editEntity} onReview={setReview} editable={editable} dirtyFor={dirtyFor} reviewDirty={reviewDirty} trace={trace}/>}
                {tab === 'parties' && <PartiesTab deal={deal} selectedId={selectedBySection.parties} onSelect={selectSection} onAdd={addEntity} onMove={moveEntity} onDelete={requestDelete} onEdit={editEntity} editable={editable} onJumpEvent={selectEvent} dirtyFor={dirtyFor} trace={trace}/>}
                {tab === 'rounds' && <RoundsTab deal={deal} selectedId={selectedBySection.rounds} onSelect={selectSection} onJumpEvent={selectEvent}/>}
                {tab === 'questions' && <QuestionsTab deal={deal} selectedId={selectedBySection.questions} onSelect={selectSection} onAdd={addEntity} onMove={moveEntity} onDelete={requestDelete} onEdit={editEntity} editable={editable} onJumpEvent={selectEvent} dirtyFor={dirtyFor} trace={trace}/>}
                {tab === 'deal' && <DealTab deal={deal} editable={editable} onEditDeal={editDeal} onEditProcess={editEntity} onAddProcess={() => addEntity('processes')} onDeleteProcess={requestDelete} dirtyDeal={dirtyDeal} dirtyFor={dirtyFor} trace={trace}/>}
                {tab === 'review' && <ReviewTab deal={deal} onOpenTab={setTab} onJumpEvent={selectEvent} trace={trace}/>}
                {tab === 'changes' && <ChangesTab data={changesData} loading={auxLoading} compare={compareState} onCompare={setCompare}/>}
                {tab === 'history' && <HistoryTab data={historyData} loading={auxLoading} editable={editable} onRestore={restore} lastSaved={lastSaved} focus={focusRevision}
                  slug={slug} onCompareRevision={revision => { setCompare({ from: `rev:${revision}`, to: 'working' }); setTab('changes'); }}/>}
                {tab === 'runs' && <RunsTab jobs={jobs} error={jobsError} loading={!jobs && !jobsError} canCancel={canRun} onCancel={cancelJob} onOpenVersion={switchVersion} deal={deal}
                  hiddenCount={orderedVersions.hiddenCount} showHidden={showHidden} onShowHidden={setShowHidden}/>}
              </>}
            </div>
            {showDock && <div className="save-dock">
              <div className="draft-actions">
                <span className="fine-print">Calculations use the saved revision.</span>
                {tab !== 'ask' && <Button appearance="subtle" size="small" disabled={saveState === 'saving' || conflict} onClick={() => setTab('ask')}>Preview edits</Button>}
                <Button appearance="subtle" size="small" disabled={saveState === 'saving'} onClick={discardAndReload}>Discard edits</Button>
              </div>
              <Field label="Reason for this revision" hint="Appears in history" orientation="horizontal">
                <Input value={reason} title="Appears in history" disabled={saveState === 'saving'} onChange={(_, data) => setReason(data.value)} placeholder="Describe the edit"/>
              </Field>
              <Button appearance="primary" className="save-button" icon={<FloppyDiskIcon size={16}/>} disabled={saveState === 'saving' || conflict} onClick={() => save()}>Save {count(staged, 'change')}</Button>
            </div>}
          </section>}
        </SplitPane>
      </>}
    </main>

    {deletePrompt && <div className="modal-backdrop" role="presentation">
      <div className="modal" ref={modalRef} role="dialog" aria-modal="true" aria-label="Delete record">
        <div className="modal-head">
          <h2>Delete <span className="mono">{deletePrompt.id}</span> · {deletePrompt.label}?</h2>
          <Button appearance="subtle" className="icon-button" onClick={() => setDeletePrompt(null)} aria-label="Close" icon={<XIcon size={16}/>}/>
        </div>
        <p>This deletion is staged until you save. If other records still reference <span className="mono">{deletePrompt.id}</span>, the server will list them so you can update references first.</p>
        <div className="modal-actions">
          <Button appearance="secondary" onClick={() => setDeletePrompt(null)}>Cancel</Button>
          <Button appearance="secondary" className="danger-outline" onClick={confirmDelete}>Stage deletion</Button>
        </div>
      </div>
    </div>}

    {rebasePrompt && <div className="modal-backdrop" role="presentation">
      <div className="modal" ref={modalRef} role="dialog" aria-modal="true" aria-label="Use as working-copy base">
        <div className="modal-head">
          <h2>Use {rebasePrompt.version.label || rebasePrompt.version.id} as the working-copy base?</h2>
          <Button appearance="subtle" className="icon-button" disabled={rebasePrompt.busy} onClick={() => setRebasePrompt(null)} aria-label="Close" icon={<XIcon size={16}/>}/>
        </div>
        <p>The working copy is replaced by this version in one new revision. Earlier revisions stay in history and can be restored.</p>
        {rebasePrompt.preview ? <ul className="rebase-list">{rebaseLines(rebasePrompt.preview).map((line, i) => <li key={i}>{line}</li>)}</ul>
          : rebasePrompt.previewError ? <p className="run-failure tone-error">What stops applying could not be listed: {rebasePrompt.previewError}</p>
          : <Loading label="Listing what stops applying"/>}
        <Field label="Reason" required hint="Appears in history">
          <Textarea value={rebasePrompt.reason} disabled={rebasePrompt.busy} onChange={(_, data) => setRebasePrompt(current => ({ ...current, reason: data.value }))}/>
        </Field>
        {rebasePrompt.error && <p className="run-failure tone-error" role="alert">{rebasePrompt.error}</p>}
        <div className="modal-actions">
          <Button appearance="secondary" disabled={rebasePrompt.busy} onClick={() => setRebasePrompt(null)}>Cancel</Button>
          <Button appearance="primary" disabled={rebasePrompt.busy || !rebasePrompt.reason.trim() || !(rebasePrompt.preview || rebasePrompt.previewError)} onClick={rebase}>{rebasePrompt.busy ? 'Rebasing…' : 'Use as base'}</Button>
        </div>
      </div>
    </div>}

    {hidePrompt && <div className="modal-backdrop" role="presentation">
      <div className="modal" ref={modalRef} role="dialog" aria-modal="true" aria-label="Hide deal">
        <div className="modal-head">
          <h2>Hide {deal?.name || slug} for both of you?</h2>
          <Button appearance="subtle" className="icon-button" disabled={hidePrompt.busy} onClick={() => setHidePrompt(null)} aria-label="Close" icon={<XIcon size={16}/>}/>
        </div>
        <p>It stays in the store and can be shown again.</p>
        {hidePrompt.error && <p className="run-failure tone-error" role="alert">{hidePrompt.error}</p>}
        <div className="modal-actions">
          <Button appearance="secondary" disabled={hidePrompt.busy} onClick={() => setHidePrompt(null)}>Cancel</Button>
          <Button appearance="primary" disabled={hidePrompt.busy} onClick={hideDeal}>{hidePrompt.busy ? 'Hiding…' : 'Hide deal'}</Button>
        </div>
      </div>
    </div>}

    {extract && <ExtractDialog user={session.user} account={extract.account} accountError={extract.accountError} instructions={extract.instructions} instructionsError={extract.instructionsError} busy={extract.busy} error={extract.error} dialogRef={modalRef}
      working={deal && !deal.pending ? deal.workspace : null}
      onStart={startExtract} onClose={() => setExtract(null)} onSettings={() => { setExtract(null); navigate('/settings'); }}/>}
  </>;
}

function Header({ onNavigate, session, page }) {
  const access = !session.user ? { tone: 'warning', label: 'Loading session' } : session.can_edit ? { tone: 'success', label: 'Edit access' } : { tone: 'muted', label: 'Read only' };
  const follow = path => event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault(); onNavigate(path);
  };
  return <header className="global-header">
    <Button appearance="subtle" className="wordmark" onClick={() => onNavigate('/')}>Ledger cockpit</Button>
    <span className="header-context">{{ deal: 'Deal workspace', activity: 'Activity', settings: 'Settings', instructions: 'Instructions' }[page] || 'Deal ledgers'}</span>
    <div className="header-user">
      {page !== 'instructions' && <a className="header-link" href="/instructions" onClick={follow('/instructions')}>Instructions</a>}
      {page !== 'activity' && <a className="header-link" href="/activity" onClick={follow('/activity')}>Activity</a>}
      {session.user && (knownUser(session.user)
        ? <a className="header-link header-name" href="/settings" title="Settings" aria-current={page === 'settings' ? 'page' : undefined} onClick={follow('/settings')}>{displayName(session.user)}</a>
        : <span className="header-name">{displayName(session.user)}</span>)}
      <span className="access-state"><Dot tone={access.tone}/>{access.label}</span>
    </div>
  </header>;
}

createRoot(document.getElementById('root')).render(<FluentProvider theme={cockpitTheme} className="cockpit"><App/></FluentProvider>);
