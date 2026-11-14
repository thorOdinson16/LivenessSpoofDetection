import React, { useCallback, useEffect, useState } from 'react';
import { reasonText } from './lib.js';

const when = (ts) => new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });

export default function Audit({ adminOk, headers, active }) {
  const [rows, setRows] = useState([]);
  const [chain, setChain] = useState(null);
  const [msg, setMsg] = useState('');

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/admin/audit?n=40', { headers: headers() });
      if (!r.ok) throw new Error(r.status === 401 ? 'Enter the admin code first.' : 'Could not load the log.');
      setRows(await r.json()); setMsg('');
    } catch (e) { setMsg(e.message); }
    fetch('/api/audit/verify').then((r) => r.json()).then(setChain).catch(() => setChain(null));
  }, [headers]);

  useEffect(() => {
    if (!adminOk || !active) return undefined;
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [adminOk, active, load]);

  if (!adminOk) return <section className="card pad"><p className="muted">The audit view is admin-only. Enter the admin code in the Admin card below.</p></section>;

  return (
    <section className="card pad">
      <div className="head" style={{ justifyContent: 'space-between' }}>
        <div className="cap" style={{ margin: 0 }}>Recent decisions</div>
        {chain && (
          <span className={`pill ${chain.intact ? 'ok' : 'bad'}`}>
            {chain.intact ? `Chain intact · ${chain.records} records` : `TAMPERING: ${chain.tampered} edited, ${chain.gaps} missing`}
            {chain.pending_sync > 0 ? ` · ${chain.pending_sync} awaiting sync` : ''}
          </span>
        )}
      </div>
      {msg && <p className="msg bad">{msg}</p>}
      <p className="hint">Metadata only: no images and no face data are ever written here. Each record is hash-chained to the previous one.</p>
      <div className="tblwrap">
        <table className="tbl">
          <thead><tr><th>Time</th><th>Who</th><th>Event</th><th>Outcome</th><th>Why</th><th>Door</th><th>Mode</th></tr></thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan="7" className="muted">No records yet.</td></tr>}
            {rows.map((r, i) => (
              <tr key={i}>
                <td>{when(r.ts)}</td>
                <td>{r.subject}</td>
                <td>{(r.kind || '').replace('_', ' ')}</td>
                <td><span className={`pill ${r.outcome === 'ALLOW' ? 'ok' : r.outcome === 'DENY' ? 'bad' : ''}`}>{r.outcome === 'REQUEST_VERIFICATION' ? 'VERIFY' : r.outcome}</span></td>
                <td>{(r.reasons || []).map(reasonText).join('; ')}</td>
                <td>{(r.zone || '').replace('-', ' ')}</td>
                <td>{r.mode}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
