import React, { useEffect, useState } from 'react';
import { Amplify } from 'aws-amplify';
import { ThemeProvider } from '@aws-amplify/ui-react';
import { FaceLivenessDetector } from '@aws-amplify/ui-react-liveness';
import '@aws-amplify/ui-react/styles.css';

const post = (url, body) =>
  fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export default function AwsLiveness({ claimed, zone, theme, onDone, onCancel }) {
  const [cfg, setCfg] = useState(null);
  const [sid, setSid] = useState(null);
  const [err, setErr] = useState(null);
  const [checking, setChecking] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const cr = await fetch('/api/aws-config');
        if (!cr.ok) throw new Error('AWS liveness is not configured');
        const c = await cr.json();
        Amplify.configure({ Auth: { Cognito: { identityPoolId: c.identity_pool_id, allowGuestAccess: true } } });
        const r = await post('/api/liveness/session', { claimed_id: claimed || null, zone });
        if (!r.ok) throw new Error((await r.json()).detail || 'Could not start AWS liveness');
        const s = await r.json();
        if (alive) { setCfg(c); setSid(s.session_id); }
      } catch (e) {
        if (alive) setErr(e.message);
      }
    })();
    return () => { alive = false; };
  }, [claimed]);

  const complete = async () => {
    setChecking(true);
    try {
      const r = await post('/api/liveness/result', { session_id: sid });
      const out = await r.json();
      onDone({ ...out, live: out.aws_confidence != null ? out.aws_confidence / 100 : undefined });
    } catch (e) {
      setErr(e.message);
      setChecking(false);
    }
  };

  return (
    <div className="modal" role="dialog" aria-modal="true">
      <div className="modal-card">
        <div className="modal-head">
          <span className="cap" style={{ margin: 0 }}>AWS Face Liveness</span>
          <button className="btn" onClick={onCancel}>Close</button>
        </div>
        {err && <p className="msg bad">{err}</p>}
        {!err && !sid && <p className="hint">Starting a secure session…</p>}
        {checking && <p className="hint">Checking result…</p>}
        {sid && !checking && (
          <ThemeProvider theme={{ name: 'liveness' }} colorMode={theme}>
            <FaceLivenessDetector
              sessionId={sid}
              region={cfg.region}
              onAnalysisComplete={complete}
              onError={(e) => setErr(e?.message || e?.state || 'Liveness check failed')}
            />
          </ThemeProvider>
        )}
      </div>
    </div>
  );
}
