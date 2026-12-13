import { useEffect, useState } from 'react';
import { Button, Field, Input } from '@fluentui/react-components';
import { ArrowSquareOutIcon, CaretRightIcon } from '@phosphor-icons/react';
import { accountAction, json } from './api';
import { dateWithYear, GROUP_LABELS, planUsageText } from './runs';
import { displayName, knownUser, shortTime } from './trace';
import { Dot, Loading } from './ui';

const PROVIDERS = ['claude', 'chatgpt', 'antigravity'];
const REVOKE = {
  chatgpt: 'To revoke the login at OpenAI too, open chatgpt.com → Settings → Security.',
  antigravity: 'To revoke access at Google too, open myaccount.google.com/permissions.',
};
const CONNECT_STEPS = { queued: 'Starting the sign-in…', completing: 'Checking the code…' };
const connection = (account, provider) => account?.[provider === 'claude' ? 'connect' : provider + '_connect'];
const active = (provider, job) => __COCKPIT__.connect[provider].includes(job?.state);

export default function SettingsPage({ session }) {
  const [account, setAccount] = useState(null);
  const [error, setError] = useState('');
  const polling = PROVIDERS.some(provider => active(provider, connection(account, provider)));

  function receive(data) {
    setAccount(data);
    setError('');
  }

  useEffect(() => {
    document.title = 'Settings · Ledger cockpit';
    let stopped = false;
    async function refresh() {
      try {
        const data = await json('/api/account');
        if (!stopped) receive(data);
      } catch (err) {
        if (!stopped) {
          setAccount(current => current || {});
          setError(err.message);
        }
      }
    }
    refresh();
    const timer = polling && setInterval(refresh, 2000);
    return () => { stopped = true; clearInterval(timer); };
  }, [polling]);

  return <>
    <div className="overview-title">
      <h1>Settings</h1>
      <p>{session.user ? displayName(session.user) : 'Signed-out visitor'}</p>
    </div>
    {error && <p className="settings-error tone-error">Your account status could not be loaded. {error}</p>}
    {!account ? <Loading label="Loading your account"/> : PROVIDERS.map(provider =>
      <AccountSection key={provider} provider={provider} session={session} account={account} onAccount={receive}/>)}
  </>;
}

function AccountSection({ provider, session, account, onAccount }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [disconnected, setDisconnected] = useState(false);
  const [token, setToken] = useState('');
  const canWrite = session.can_edit && knownUser(session.user);
  const name = GROUP_LABELS[provider];
  const info = account[provider] || {};
  const job = connection(account, provider);
  const claude = provider === 'claude', gpt = provider === 'chatgpt';
  const engines = (account.engines || []).filter(e => e.account === provider && !e.legacy).map(e => e.label);
  const titles = new Intl.ListFormat('en').format(engines) || (gpt ? 'GPT' : 'Gemini');
  const expiry = claude ? 'Expires' : gpt ? 'Login expires' : 'Access token';
  const revoke = REVOKE[provider] || '';

  async function act(action, fields = {}) {
    setBusy(true);
    setError('');
    try {
      onAccount(await accountAction(session, provider, { action, ...fields }));
      setDisconnected(action === 'disconnect');
      if (action === 'token') setToken('');
      return true;
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function disconnect() {
    const prompt = 'Disconnect your ' + name + ' account? This removes the login from the cockpit. Reconnect to start new runs. ' + revoke;
    if (window.confirm(prompt.trim())) act('disconnect');
  }

  const heading = provider + '-account-head';
  return <section className="settings-section" aria-labelledby={heading}>
    <div className="section-head"><h2 id={heading}>{name} account</h2></div>
    <p className="section-note">{claude
      ? 'Your extractions use your Claude plan. The cockpit server stores your token privately and never displays it again.'
      : <>{titles} runs use your own {gpt ? 'ChatGPT' : 'Google AI'} plan. The cockpit server saves your {name} login for your runs only.</>}</p>
    {!canWrite && <p className="settings-line">Sign in with edit access to connect your {name} account.</p>}
    <dl className="settings-status">
      <div><dt>Status</dt><dd>{info.connected
        ? <><Dot tone="success"/>Connected{info.connected_at && <> since <span className="mono">{shortTime(info.connected_at)}</span></>}</>
        : <><Dot tone="muted"/>Not connected</>}</dd></div>
      {info.connected && info.email && <div><dt>Account</dt><dd className="mono">{info.email}</dd></div>}
      {info.connected && info.expires_at && <div><dt>{expiry}</dt><dd className="mono">{claude ? dateWithYear(info.expires_at) : shortTime(info.expires_at)}</dd></div>}
      {info.connected && claude && <div><dt>Plan usage</dt><dd className="mono">{planUsageText(info.plan_usage) || 'Recorded after your first run'}</dd></div>}
      {info.connected && gpt && <div><dt>Last refreshed</dt><dd className="mono">{info.last_refresh ? shortTime(info.last_refresh) : 'Not yet'}</dd></div>}
    </dl>
    {info.connected && !claude && <p className="settings-line">{gpt
      ? 'The server renews the login automatically when you start a GPT run near expiry. If renewal fails, reconnect here.'
      : 'The server stores your refresh token so each isolated run can renew access without changing your host login.'}</p>}
    {canWrite && !active(provider, job) && <div className="settings-actions">
      <Button appearance={info.connected ? 'secondary' : 'primary'} disabled={busy} onClick={() => act('connect')}>
        {info.connected ? 'Reconnect' : 'Connect'} {name} account
      </Button>
      {info.connected && <Button appearance="secondary" className="danger-outline" disabled={busy} onClick={disconnect}>Disconnect</Button>}
    </div>}
    {disconnected && !info.connected && revoke && <p className="settings-line">Disconnected. {revoke}</p>}
    {job && <ConnectFlow key={job.job_id} provider={provider} job={job} busy={busy} act={act} canWrite={canWrite}/>}
    {error && <p className="settings-error tone-error" role="alert">{error}</p>}
    {claude && canWrite && <details className="settings-fallback">
      <summary><CaretRightIcon size={14} className="caret" aria-hidden="true"/>Paste a token instead</summary>
      <p>Run <code className="mono">claude setup-token</code> on a computer with Claude Code installed, approve with your claude.ai login and paste the token beginning with <code className="mono">sk-ant-oat</code>.</p>
      <form className="settings-inline" onSubmit={event => { event.preventDefault(); act('token', { token: token.trim() }); }}>
        <Field label="Token"><Input type="password" autoComplete="off" value={token} onChange={(_, data) => setToken(data.value)}/></Field>
        <Button type="submit" appearance="secondary" disabled={busy || !token.trim()}>Save token</Button>
      </form>
    </details>}
  </section>;
}

function ConnectFlow({ provider, job, busy, act, canWrite }) {
  const [code, setCode] = useState('');
  const { state, job_id, link, error } = job;
  if (state === 'completed') return <p className="settings-line tone-success">{GROUP_LABELS[provider]} account connected.</p>;
  if (state === 'cancelled') return <p className="settings-line">Connecting was cancelled.</p>;
  if (state === 'failed') return <p className="settings-error tone-error">Connecting failed. {error}</p>;
  if (!active(provider, job)) return null;

  const device = state === 'waiting_for_approval', google = provider === 'antigravity';
  async function submit(event) {
    event.preventDefault();
    if (code.trim() && await act('code', { job_id, code: code.trim() })) setCode('');
  }

  return <div className="connect-flow" aria-live="polite">
    {link && (device || state === 'waiting_for_code') ? <>
      <ol>
        <li>
          <span>Open this link and sign in with your {google ? 'Google' : GROUP_LABELS[provider]} account</span>
          <a className="connect-link mono" href={link} target="_blank" rel="noopener noreferrer">{link}<ArrowSquareOutIcon size={12} aria-hidden="true"/></a>
        </li>
        <li>{device ? <span>Enter this code <strong className="device-code mono">{job.code || '…'}</strong></span> : <>
          <span>{google ? 'Paste the authorization code or full redirect URL' : 'Paste the code shown'}</span>
          <form className="settings-inline" onSubmit={submit}>
            <Field label={google ? 'Code or URL' : 'Code'}><Input className="mono" autoComplete="off" value={code} disabled={busy || !canWrite} onChange={(_, d) => setCode(d.value)}/></Field>
            <Button type="submit" appearance="primary" disabled={busy || !canWrite || !code.trim()}>Submit</Button>
          </form>
        </>}</li>
      </ol>
      {device && <p className="settings-line"><Dot tone="warning"/>Waiting for you to approve…</p>}
    </> : <p className="settings-line"><Dot tone="warning"/>{CONNECT_STEPS[state] || 'Waiting for the sign-in link…'}</p>}
    {error && <p className="settings-error tone-error">{error}</p>}
    {canWrite && <Button appearance="secondary" disabled={busy} onClick={() => act('cancel', { job_id })}>Cancel</Button>}
  </div>;
}
