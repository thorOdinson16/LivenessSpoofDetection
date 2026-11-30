import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';

import Audit from './Audit.jsx';
import Cue from './Cue.jsx';
import People from './People.jsx';
import Results from './Results.jsx';
import { CHALLENGE_TEXT, reasonText } from './lib.js';

const AwsLiveness = lazy(() => import('./AwsLiveness.jsx'));

const WS_BASE = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function frameBuffer(tsSec, jpegBlob) {
  return jpegBlob.arrayBuffer().then((buf) => {
    const out = new Uint8Array(8 + buf.byteLength);
    new DataView(out.buffer).setFloat64(0, tsSec, true);
    out.set(new Uint8Array(buf), 8);
    return out.buffer;
  });
}

export default function App() {
  const videoRef = useRef(null);
  const canvasRef = useRef(document.createElement('canvas'));
  const [tab, setTab] = useState('verify');
  const [camErr, setCamErr] = useState(null);
  const [people, setPeople] = useState([]);
  const [claimed, setClaimed] = useState('');
  const [phase, setPhase] = useState('idle'); // idle | capturing | deciding | done
  const [prompt, setPrompt] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [enrollId, setEnrollId] = useState('');
  const [enrollName, setEnrollName] = useState('');
  const [enrollEmail, setEnrollEmail] = useState('');
  const [enrollRole, setEnrollRole] = useState('student');
  const [zone, setZone] = useState('main-gate');
  const [pol, setPol] = useState(null);
  const [net, setNet] = useState(null);
  const [linkLost, setLinkLost] = useState(false);
  const [adminCode, setAdminCode] = useState(() => { try { return sessionStorage.getItem('liveness-admin') || ''; } catch { return ''; } });
  const [adminInput, setAdminInput] = useState('');
  const [adminOk, setAdminOk] = useState(false);
  const [adminMsg, setAdminMsg] = useState('');
  const [chain, setChain] = useState(null);
  const [cue, setCue] = useState(null);
  const [totpCode, setTotpCode] = useState('');
  const [stepMsg, setStepMsg] = useState('');
  const [lvOpen, setLvOpen] = useState(false);
  const [otpCode, setOtpCode] = useState('');
  const [otpInfo, setOtpInfo] = useState(null);
  const [health, setHealth] = useState(null);
  const [theme, setTheme] = useState(() => {
    try { return localStorage.getItem('liveness-theme') || 'light'; } catch { return 'light'; }
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try { localStorage.setItem('liveness-theme', theme); } catch { /* storage unavailable */ }
  }, [theme]);

  // The enrolled list is admin-only: at the kiosk people type their own ID (or leave it empty for face-only search).
  const loadPeople = useCallback(() => {
    if (!adminOk) { setPeople([]); return Promise.resolve(); }
    return fetch('/api/people', { headers: { 'X-Admin-Code': adminCode } })
      .then((r) => (r.ok ? r.json() : [])).then(setPeople).catch(() => setPeople([]));
  }, [adminOk, adminCode]);

  useEffect(() => {
    navigator.mediaDevices
      .getUserMedia({ video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: 'user' }, audio: false })
      .then((s) => { videoRef.current.srcObject = s; })
      .catch(() => setCamErr('Cannot access the camera. Allow camera permission and reload.'));
    fetch('/health').then((r) => r.json()).then(setHealth).catch(() => setHealth({ ready: false }));
    fetch('/api/policy').then((r) => r.json()).then((p) => { setPol(p); setZone(p.default_zone); }).catch(() => {});
  }, []);

  useEffect(() => { loadPeople(); }, [loadPeople]);   // reloads when admin is unlocked or locked

  // Kiosk heartbeat: mode (online/offline), sync queue, demo clock. Two misses in a row = lost contact => locked.
  useEffect(() => {
    let misses = 0, alive = true;
    const poll = async () => {
      try {
        const r = await fetch('/api/status', { cache: 'no-store' });
        if (!r.ok) throw new Error('bad status');
        const j = await r.json();
        if (!alive) return;
        misses = 0; setLinkLost(false); setNet(j);
      } catch {
        misses += 1;
        if (alive && misses >= 2) setLinkLost(true);
      }
    };
    poll();
    const t = setInterval(poll, 3000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  useEffect(() => {
    if (net && !net.admin_protected) setAdminOk(true);
    else if (net && adminCode && !adminOk) unlock(adminCode);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [net?.admin_protected]);

  const refreshStatus = () => fetch('/api/status').then((r) => r.json()).then(setNet).catch(() => {});
  const setOffline = async (on) => {
    const r = await fetch('/api/offline', { method: 'POST', headers: adminHeaders(), body: JSON.stringify({ simulate: on }) });
    if (r.status === 401) setAdminOk(false);
    refreshStatus();
  };
  const adminHeaders = useCallback(() => ({ 'Content-Type': 'application/json', 'X-Admin-Code': adminCode }), [adminCode]);
  const setClock = async (preset) => {
    const r = await fetch('/api/demo/clock', { method: 'POST', headers: adminHeaders(), body: JSON.stringify({ preset }) });
    if (r.status === 401) setAdminOk(false);
    refreshStatus();
  };
  const unlock = async (code) => {
    const r = await fetch('/api/admin/check', { method: 'POST', headers: { 'X-Admin-Code': code } });
    if (r.ok) {
      setAdminCode(code); setAdminOk(true); setAdminMsg('');
      try { sessionStorage.setItem('liveness-admin', code); } catch { /* ignore */ }
    } else {
      setAdminOk(false); setAdminMsg(r.status === 429 ? 'Too many wrong codes: wait a minute.' : 'Wrong admin code.');
    }
  };
  const verifyChain = () => fetch('/api/audit/verify').then((r) => r.json()).then(setChain).catch(() => setChain(null));

  const grab = async () => {
    const v = videoRef.current, c = canvasRef.current;
    const sw = v.videoWidth || 640, sh = v.videoHeight || 480;
    const k = Math.min(1, 640 / sw);                       // cap at 640 px wide: faster encode and upload
    c.width = Math.round(sw * k); c.height = Math.round(sh * k);
    c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
    const blob = await new Promise((res) => c.toBlob(res, 'image/jpeg', 0.75));
    return frameBuffer(performance.now() / 1000, blob);
  };

  // Streams n frames over the socket at the given interval; the server analyses them as they arrive.
  const streamFrames = async (ws, n, intervalMs, promptFor) => {
    const t0 = performance.now();
    for (let i = 0; i < n; i++) {
      const due = t0 + i * intervalMs;
      if (promptFor) setPrompt(promptFor(i, n));
      ws.send(await grab());
      await sleep(Math.max(0, due + intervalMs - performance.now()));
    }
    return t0;
  };

  const runVerify = async (stepup = false) => {
    setError(null); setResult(null); setOtpInfo(null); setStepMsg(''); setPhase('capturing');
    try {
      const sres = await fetch('/api/session', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ claimed_id: claimed || null, stepup, zone }),
      });
      if (!sres.ok) throw new Error((await sres.json()).detail || 'Could not start session');
      const s = await sres.json();
      const ws = new WebSocket(`${WS_BASE}/ws/${s.session_id}?nonce=${encodeURIComponent(s.nonce)}`);
      await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('Connection failed')); });
      const decision = new Promise((res) => { ws.onmessage = (m) => res(JSON.parse(m.data)); });

      let n = 12, interval = 66;      // 0.8 s burst: keeps first-frame-to-decision under the 2 s budget
      let promptFor = (i, total) => (i < total * 0.3 ? 'Look at the camera' : 'Blink now');
      if (stepup && s.challenge) {
        n = 24; interval = 125;          // 3 s to act (8 frames/s is enough to catch a blink)
        setPrompt('');
        setCue({ steps: s.challenge, count: 3, active: -1, ms: n * interval });
        for (const k of [3, 2, 1]) { setCue((c) => ({ ...c, count: k })); await sleep(700); }
        setCue((c) => ({ ...c, count: 0, active: 0 }));
        promptFor = (i, total) => {
          const idx = Math.min(Math.floor((i / total) * s.challenge.length), s.challenge.length - 1);
          setCue((c) => (c && c.active !== idx ? { ...c, active: idx } : c));
          return CHALLENGE_TEXT[s.challenge[idx]];
        };
      }
      const t0 = await streamFrames(ws, n, interval, promptFor);
      setCue(null);
      setPhase('deciding'); setPrompt('Checking…');
      ws.send(JSON.stringify({ t: 'end' }));
      const out = await decision;
      out.client_ms = performance.now() - t0;   // first frame sent -> decision received
      out.challenge_list = s.challenge;
      setResult(out); setPhase('done'); setPrompt('');
      try { ws.close(); } catch { /* ignore */ }
    } catch (e) {
      setCue(null);
      setError(e.message); setPhase('idle'); setPrompt('');
    }
  };

  const runEnroll = async () => {
    setError(null); setResult(null); setPhase('capturing');
    try {
      const ws = new WebSocket(`${WS_BASE}/ws/enroll`);
      await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('Connection failed')); });
      const reply = new Promise((res) => { ws.onmessage = (m) => res(JSON.parse(m.data)); });
      ws.send(JSON.stringify({ t: 'auth', code: adminCode }));   // checked before the server accepts any frame
      const hints = ['Look straight at the camera', 'Turn slightly left', 'Look straight', 'Turn slightly right', 'Look straight'];
      await streamFrames(ws, 20, 500, (i, n) => hints[Math.floor((i / n) * hints.length)]);
      setPhase('deciding'); setPrompt('Saving…');
      ws.send(JSON.stringify({ t: 'end', person_id: enrollId.trim(), name: enrollName.trim(), email: enrollEmail.trim(), role: enrollRole }));
      const r = await reply;
      if (!r.ok) throw new Error(r.reason || 'Enrolment failed');
      await loadPeople();
      setClaimed(enrollId.trim());
      setResult({ outcome: 'ENROLLED', reasons: [`${enrollName} enrolled`] });
      setPhase('done'); setPrompt('');
    } catch (e) {
      setError(e.message); setPhase('idle'); setPrompt('');
    }
  };

  const feat = net?.features || {};                         // optional AWS add-on: offer only what the server has

  // Who the codes are for: the person picked, or the person the face check identified (face-only lookups).
  const stepPerson = claimed || result?.stepup_person || result?.identity?.best_id || '';
  const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const explain = (r, j) => {
    const d = String(j.detail || '');
    if (r.status === 403 && d.startsWith('liveness_step_required')) return `Liveness was not confirmed: do the quick challenge${feat.aws_liveness ? ' (or AWS liveness)' : ''} first, then use a code.`;
    if (r.status === 403) return 'Do a face check first: codes only work right after a face attempt.';
    if (r.status === 409) return d.startsWith('no email') ? 'No email on file for this person.' : 'No authenticator is set up for this person.';
    if (r.status === 429) return 'Too many wrong codes: wait a minute.';
    if (r.status === 503) return 'Needs the central server (offline).';
    if (d.startsWith('email_not_sent')) return 'Email could not be sent (is the address verified in SES?).';
    return 'Could not complete that.';
  };
  const requestOtp = async () => {
    setStepMsg('');
    const r = await post('/api/otp/request', { person_id: stepPerson });
    const j = await r.json().catch(() => ({}));
    if (r.ok) setOtpInfo(j); else { setOtpInfo(null); setStepMsg(explain(r, j)); }
  };
  const finishWithCode = (j) => {
    setResult((prev) => ({ ...prev, ...j, signals: undefined, live: undefined, client_ms: null, action: j.action || null, otp: true }));
    setOtpInfo(null); setOtpCode(''); setTotpCode('');
  };
  const verifyOtp = async () => {
    const r = await post('/api/otp/verify', { person_id: stepPerson, code: otpCode });
    const j = await r.json().catch(() => ({}));
    if (r.ok) finishWithCode(j); else setStepMsg(explain(r, j));
  };
  const verifyTotp = async () => {
    const r = await post('/api/totp/verify', { person_id: stepPerson, code: totpCode });
    const j = await r.json().catch(() => ({}));
    if (r.ok) finishWithCode(j); else setStepMsg(explain(r, j));
  };

  const busy = phase === 'capturing' || phase === 'deciding';
  const offline = net?.mode === 'offline';
  const standalone = !!net && !feat.central;                // no AWS: this kiosk is the only copy
  const locked = linkLost;
  const camClass = phase === 'capturing' ? 'rec' : result?.outcome === 'ALLOW' ? 'allow' : result?.outcome === 'DENY' ? 'deny' : result?.outcome === 'REQUEST_VERIFICATION' ? 'verify' : '';
  const chip = phase === 'capturing' ? 'Capturing' : phase === 'deciding' ? 'Analysing' : 'Ready';
  const switchTab = (t) => { setTab(t); setResult(null); setPhase('idle'); setError(null); };

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <span className="mark">LV</span>
          <span className="divider" />
          <span className="title">Liveness Check</span>
        </div>
        <div className="status">
          <i className={`dot ${linkLost ? 'bad' : offline ? 'warn' : health?.ready ? 'on' : ''}`} />
          {linkLost ? 'Kiosk service unreachable' : offline ? 'Offline fail-safe' : health ? (health.ready ? `${standalone ? 'Local' : 'Online'} · ${health.enrolled} enrolled` : 'Server not ready') : 'Connecting…'}
          {net?.clock?.now && <span className={`clock ${net.clock.demo ? 'demo' : ''}`}>{net.clock.demo ? 'Demo clock ' : ''}{net.clock.now}</span>}
        </div>
        <div className="seg">
          <button className={tab === 'verify' ? 'on' : ''} onClick={() => switchTab('verify')}>Verify</button>
          <button className={tab === 'enroll' ? 'on' : ''} onClick={() => switchTab('enroll')}>Enrol</button>
          <button className={tab === 'people' ? 'on' : ''} onClick={() => switchTab('people')}>People</button>
          <button className={tab === 'audit' ? 'on' : ''} onClick={() => switchTab('audit')}>Audit</button>
          <button className={tab === 'results' ? 'on' : ''} onClick={() => switchTab('results')}>Results</button>
        </div>
        <button className="theme" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
          aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'} title="Toggle theme">
          {theme === 'dark' ? (
            <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>
          ) : (
            <svg viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" /></svg>
          )}
        </button>
      </header>

      {locked && (
        <div className="banner bad"><b>Access locked.</b> This kiosk lost contact with its decision service. No one can be admitted until it reconnects.</div>
      )}
      {!locked && offline && (
        <div className="banner warn">
          <b>Offline fail-safe mode.</b> {standalone ? 'A lost connection is being simulated' : 'Central services are unreachable'},
          so decisions use stricter local checks and an active challenge is required before entry.{' '}
          {standalone ? 'Enrolment and changes are paused.' : 'Emailed codes, AWS liveness and enrolment are paused.'}
          {net.pending_sync > 0 && <span> {net.pending_sync} decision{net.pending_sync === 1 ? '' : 's'} waiting to sync.</span>}
        </div>
      )}
      {!locked && !offline && net?.last_flush_count > 0 && net.last_flush && (Date.now() / 1000 - net.last_flush) < 60 && (
        <div className="banner ok">Back online. {net.last_flush_count} offline decision{net.last_flush_count === 1 ? '' : 's'} synced to the central log.</div>
      )}

      <main className="layout" style={{ display: tab === 'verify' || tab === 'enroll' ? undefined : 'none' }}>
        <section className="card stage">
          <div className={`cam ${camClass}`}>
            <video ref={videoRef} autoPlay playsInline muted />
            <div className="corners"><i /><i /><i /><i /></div>
            <div className="oval" />
            <span className="chip"><i className="pulse" />{chip}</span>
            {prompt && !cue && <div className="prompt">{prompt}</div>}
            {cue && <Cue cue={cue} />}
          </div>
          {camErr && <p className="msg bad">{camErr}</p>}

          {tab === 'verify' ? (
            <div className="controls">
              <div className="field">
                <label>Identity</label>
                {people.length ? (
                  <select value={claimed} onChange={(e) => setClaimed(e.target.value)} disabled={busy}>
                    <option value="">Face only: search everyone</option>
                    {people.map((p) => <option key={p.person_id} value={p.person_id}>{p.name} · {p.person_id} · {p.role}</option>)}
                  </select>
                ) : (
                  <input value={claimed} onChange={(e) => setClaimed(e.target.value.trim())} disabled={busy} maxLength={40}
                    placeholder="Your ID (empty = face only)" autoComplete="off" />
                )}
              </div>
              <div className="field" style={{ maxWidth: 170 }}>
                <label>Door</label>
                <select value={zone} onChange={(e) => setZone(e.target.value)} disabled={busy}>
                  {(pol?.zones || ['main-gate']).map((z) => <option key={z} value={z}>{z.replace('-', ' ')}{(pol?.high_security_zones || []).includes(z) ? ' (high security)' : ''}</option>)}
                </select>
              </div>
              <button className="btn primary" disabled={busy || locked || !health?.ready} onClick={() => runVerify(false)}>
                {busy ? 'Working…' : 'Start check'}
              </button>
            </div>
          ) : (
            <div className="controls">
              <div className="field"><label>Badge / ID</label><input value={enrollId} onChange={(e) => setEnrollId(e.target.value)} placeholder="emp-001" /></div>
              <div className="field"><label>Full name</label><input value={enrollName} onChange={(e) => setEnrollName(e.target.value)} placeholder="Jane Doe" /></div>
              <div className="field" style={{ maxWidth: 150 }}><label>Role</label>
                <select value={enrollRole} onChange={(e) => setEnrollRole(e.target.value)}>
                  {Object.keys(pol?.roles || { student: 1 }).map((r) => <option key={r} value={r}>{r}</option>)}
                </select></div>
              {feat.email_codes && <div className="field"><label>Email (for codes)</label><input type="email" value={enrollEmail} onChange={(e) => setEnrollEmail(e.target.value)} placeholder="name@example.com" /></div>}
              <button className="btn primary" disabled={busy || locked || offline || !adminOk || !enrollId.trim() || !enrollName.trim()} onClick={runEnroll}>{busy ? 'Working…' : 'Enrol face'}</button>
            </div>
          )}
          {tab === 'enroll' && !adminOk && <p className="msg bad">Enrolment is admin-only: enter the admin code in the Admin card below.</p>}
          {error && <p className="msg bad">{error}</p>}
        </section>

        <aside className="side">
          {!result && <Idle tab={tab} />}
          {result && <Result r={result} />}
          {result?.outcome === 'REQUEST_VERIFICATION' && tab === 'verify' && (
            <div className="card actions">
              <div className="cap">Additional verification</div>
              <div className="btnrow">
                <button className="btn primary" onClick={() => runVerify(true)} disabled={busy}>Quick challenge</button>
                {feat.aws_liveness && <button className="btn" onClick={() => setLvOpen(true)} disabled={busy || offline} title={offline ? 'Needs the central server' : ''}>AWS liveness check</button>}
                <button className="btn" onClick={() => runVerify(false)} disabled={busy}>Recapture</button>
                {stepPerson && feat.email_codes && <button className="btn" onClick={requestOtp} disabled={busy || offline} title={offline ? 'Needs the central server' : ''}>Email a code</button>}
              </div>
              {otpInfo && (
                <div className="otp">
                  {otpInfo.error ? <span className="msg bad">{otpInfo.error}</span> : (
                    <>
                      <input value={otpCode} onChange={(e) => setOtpCode(e.target.value)} placeholder="6-digit code" maxLength={6} inputMode="numeric" />
                      <button className="btn primary" onClick={verifyOtp}>Confirm</button>
                      {otpInfo.to && <span className="hint">Code sent to {otpInfo.to}</span>}
                    </>
                  )}
                </div>
              )}
              {stepPerson && (
                <div className="otp">
                  <input value={totpCode} onChange={(e) => setTotpCode(e.target.value.replace(/\D/g, ''))} placeholder="Authenticator code" maxLength={6} inputMode="numeric"
                    onKeyDown={(e) => e.key === 'Enter' && totpCode.length === 6 && verifyTotp()} />
                  <button className="btn" onClick={verifyTotp} disabled={busy || totpCode.length !== 6}>Use authenticator</button>
                  <span className="hint">Works offline</span>
                </div>
              )}
              {result?.stepup_needs === 'liveness' && <p className="hint">Liveness was not confirmed: start with the quick challenge{feat.aws_liveness ? ' or the AWS liveness check' : ''}. Codes work after that.</p>}
              {stepMsg && <p className="msg bad">{stepMsg}</p>}
            </div>
          )}
          {result?.signals && <Signals s={result.signals} />}
        </aside>
      </main>
      {tab === 'people' && <People adminOk={adminOk} headers={adminHeaders} pol={pol} offline={offline} emailCodes={feat.email_codes} onChanged={loadPeople} />}
      {tab === 'audit' && <Audit adminOk={adminOk} headers={adminHeaders} active />}
      {tab === 'results' && <Results adminOk={adminOk} headers={adminHeaders} active />}
      {net && (
        <section className="card demo">
          <div className="cap">Admin and audit</div>
          <div className="demo-row">
            {net.admin_protected && !adminOk && (
              <div className="field">
                <label>Admin code</label>
                <input type="password" value={adminInput} onChange={(e) => setAdminInput(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && unlock(adminInput)} placeholder="Enter to enrol and use demo controls" />
              </div>
            )}
            {net.admin_protected && !adminOk && <button className="btn primary" onClick={() => unlock(adminInput)}>Unlock</button>}
            {adminOk && <span className="hint">{net.admin_protected ? 'Admin unlocked' : 'Admin code not set: admin actions are open'}</span>}
            {adminMsg && <span className="msg bad" style={{ margin: 0 }}>{adminMsg}</span>}
            <button className="btn" onClick={verifyChain}>Verify audit log</button>
            {chain && (
              <span className={`hint ${chain.intact ? '' : 'warnTxt'}`}>
                {chain.intact ? `Chain intact: ${chain.records} records` : `TAMPERING DETECTED: ${chain.tampered} edited, ${chain.gaps} missing`}
                {chain.pending_sync > 0 ? ` · ${chain.pending_sync} not yet synced` : ''}
              </span>
            )}
          </div>
        </section>
      )}
      {net?.demo_controls && adminOk && (
        <section className="card demo">
          <div className="cap">Demo controls</div>
          <div className="demo-row">
            <div className="field">
              <label>Campus clock</label>
              <select value={net.clock.demo ? 'custom' : 'live'} onChange={(e) => e.target.value !== 'custom' && setClock(e.target.value)}>
                <option value="live">Live time</option>
                <option value="weekday_day">Weekday 10:00</option>
                <option value="weekday_grace">Weekday 20:10 (just after student hours)</option>
                <option value="weekday_night">Weekday 23:00</option>
                <option value="weekend">Saturday 11:00</option>
                {net.clock.demo && <option value="custom" disabled>Demo clock active</option>}
              </select>
            </div>
            <label className="switch">
              <input type="checkbox" checked={!!net.simulated} onChange={(e) => setOffline(e.target.checked)} />
              <span>Simulate lost connection</span>
            </label>
            {!standalone && <span className="hint">{net.pending_sync > 0 ? `${net.pending_sync} decision(s) queued for sync` : 'Sync queue empty'}</span>}
          </div>
        </section>
      )}
      {lvOpen && (
        <Suspense fallback={null}>
          <AwsLiveness
            claimed={claimed}
            zone={zone}
            theme={theme}
            onCancel={() => setLvOpen(false)}
            onDone={(out) => { setLvOpen(false); setResult(out); setOtpInfo(null); }}
          />
        </Suspense>
      )}
    </div>
  );
}

function Idle({ tab }) {
  const steps = tab === 'verify'
    ? ['Choose your identity, or search by face only', 'Select Start check and look at the camera', 'Blink when prompted. The decision takes under 2 seconds']
    : ['Enter a badge ID and full name', 'Select Enrol face and look at the camera', 'Turn your head slightly when prompted'];
  return (
    <div className="card idle">
      <div className="cap">{tab === 'verify' ? 'How it works' : 'Enrolment'}</div>
      <ol>{steps.map((t, i) => <li key={i}><span className="n">{i + 1}</span>{t}</li>)}</ol>
    </div>
  );
}

const ICON = { ALLOW: '✓', REQUEST_VERIFICATION: '!', DENY: '✕', ENROLLED: '✓' };
const TITLE = { ALLOW: 'Access granted', REQUEST_VERIFICATION: 'Verification needed', DENY: 'Access denied', ENROLLED: 'Enrolled' };

function Result({ r }) {
  const tiles = [];
  if (r.client_ms != null) tiles.push(['Decision time', `${(r.client_ms / 1000).toFixed(2)} s`, r.client_ms < 2000 ? 'ok' : 'warn']);
  if (r.live != null) tiles.push(['Liveness', r.live.toFixed(2)]);
  if (r.identity && !r.identity.error) tiles.push(['Identity', r.identity.best.toFixed(2)]);
  return (
    <div className={`card result ${r.outcome}`}>
      <div className="head">
        <span className="badge">{ICON[r.outcome] || '•'}</span>
        <div>
          <div className="verdict">{r.outcome === 'REQUEST_VERIFICATION' ? 'REQUEST VERIFICATION' : r.outcome}</div>
          <div className="sub">{TITLE[r.outcome] || ''}{r.identity?.best_id && r.outcome === 'ALLOW' ? ` · ${r.identity.best_id}` : ''}</div>
        </div>
      </div>
      <ul className="reasons">{(r.reasons || []).map((x) => <li key={x}>{reasonText(x)}</li>)}</ul>
      {r.schedule && (
        <div className="sched">
          <span><b>{(r.schedule.zone || '').replace('-', ' ')}</b> · {r.schedule.role} · {r.schedule.now}</span>
          <span>{r.schedule.window}</span>
        </div>
      )}
      {r.mode === 'offline' && <div className="hint">Decided in offline fail-safe mode</div>}
      {r.challenge && (
        <div className="hint">Challenge {r.challenge.passed ? 'completed' : 'not completed'}: {(r.challenge_list || []).map((c) => CHALLENGE_TEXT[c]).join(', then ')}</div>
      )}
      {tiles.length > 0 && (
        <div className="tiles">
          {tiles.map(([k, v, c]) => <div key={k} className="tile"><span>{k}</span><b className={c || ''}>{v}</b></div>)}
        </div>
      )}
    </div>
  );
}

function Signals({ s }) {
  const names = { antispoof: 'Anti-spoof model', device: 'Phone / screen in view', planar: 'Flat-surface test', moire: 'Screen-pattern test', motion: 'Natural motion' };
  return (
    <div className="card sigs">
      <div className="cap">Liveness checks</div>
      {Object.entries(names).map(([k, label]) => {
        const v = s[k]?.score;
        const tone = v == null ? 'na' : v >= 0.7 ? 'hi' : v >= 0.35 ? 'mid' : 'lo';
        return (
          <div key={k} className="sig">
            <div className="line"><span>{label}</span><b>{v == null ? 'n/a' : v.toFixed(2)}</b></div>
            <div className="bar"><i className={tone} style={{ width: `${Math.round((v ?? 0) * 100)}%` }} /></div>
          </div>
        );
      })}
    </div>
  );
}
