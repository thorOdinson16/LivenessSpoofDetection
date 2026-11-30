import React, { useCallback, useEffect, useState } from 'react';
import QRCode from 'qrcode';

const pretty = (z) => z.replace('-', ' ');

export default function People({ adminOk, headers, pol, offline, emailCodes, onChanged }) {
  const [rows, setRows] = useState([]);
  const [msg, setMsg] = useState('');
  const [edit, setEdit] = useState(null);
  const [qr, setQr] = useState(null);

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/admin/people', { headers: headers() });
      if (!r.ok) throw new Error(r.status === 401 ? 'Enter the admin code first.' : 'Could not load people.');
      setRows(await r.json()); setMsg('');
    } catch (e) { setMsg(e.message); }
  }, [headers]);

  useEffect(() => { if (adminOk) load(); }, [adminOk, load]);

  const save = async () => {
    const body = { role: edit.role, zones: edit.defaultDoors ? null : edit.zones, valid_from: edit.valid_from || null, valid_to: edit.valid_to || null };
    const r = await fetch(`/api/people/${edit.person_id}/policy`, { method: 'PUT', headers: headers(), body: JSON.stringify(body) });
    if (!r.ok) { setMsg((await r.json().catch(() => ({}))).detail || 'Could not save.'); return; }
    setEdit(null); await load(); onChanged?.();
  };

  const setupTotp = async (p) => {
    if (p.has_totp && !window.confirm(`Replace ${p.name}'s authenticator? The old one stops working.`)) return;
    const r = await fetch(`/api/people/${p.person_id}/totp`, { method: 'POST', headers: headers() });
    if (!r.ok) { setMsg((await r.json().catch(() => ({}))).detail || 'Could not create the authenticator.'); return; }
    const j = await r.json();
    setQr({ name: p.name, secret: j.secret, img: await QRCode.toDataURL(j.uri, { margin: 1, width: 220 }) });
    load();
  };

  const remove = async (p) => {
    if (!window.confirm(`Delete ${p.name} (${p.person_id})? Their face data is removed everywhere.`)) return;
    const r = await fetch(`/api/people/${p.person_id}`, { method: 'DELETE', headers: headers() });
    if (!r.ok) setMsg((await r.json().catch(() => ({}))).detail || 'Could not delete.');
    await load(); onChanged?.();
  };

  if (!adminOk) return <section className="card pad"><p className="muted">People management is admin-only. Enter the admin code in the Admin card below.</p></section>;

  return (
    <section className="card pad">
      <div className="cap">Enrolled people</div>
      {msg && <p className="msg bad">{msg}</p>}
      {offline && <p className="msg warn">Offline: changes are paused.</p>}
      <div className="tblwrap">
        <table className="tbl">
          <thead><tr><th>Person</th><th>Role</th><th>Doors</th><th>Valid</th><th>Authenticator</th><th /></tr></thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan="6" className="muted">Nobody is enrolled yet.</td></tr>}
            {rows.map((p) => (
              <tr key={p.person_id}>
                <td><b>{p.name}</b><div className="muted">{p.person_id}{p.email ? ` · ${p.email}` : emailCodes ? ' · no email' : ''}</div></td>
                <td>{p.role}</td>
                <td>{p.zones ? p.zones.map(pretty).join(', ') : 'role default'}</td>
                <td>{p.valid_from || p.valid_to ? `${p.valid_from || '…'} to ${p.valid_to || '…'}` : 'always'}</td>
                <td>{p.has_totp ? <span className="pill ok">set up</span> : <span className="pill">none</span>}</td>
                <td className="acts">
                  <button className="btn sm" disabled={offline} onClick={() => setEdit({ ...p, defaultDoors: !p.zones, zones: p.zones || [], valid_from: p.valid_from || '', valid_to: p.valid_to || '' })}>Edit</button>
                  <button className="btn sm" disabled={offline} onClick={() => setupTotp(p)}>{p.has_totp ? 'Reset authenticator' : 'Set up authenticator'}</button>
                  <button className="btn sm danger" disabled={offline} onClick={() => remove(p)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {edit && (
        <div className="modal" role="dialog" aria-modal="true">
          <div className="modal-card">
            <div className="modal-head"><span className="cap" style={{ margin: 0 }}>Edit {edit.name}</span><button className="btn" onClick={() => setEdit(null)}>Close</button></div>
            <div className="field"><label>Role</label>
              <select value={edit.role} onChange={(e) => setEdit({ ...edit, role: e.target.value })}>
                {Object.keys(pol?.roles || {}).map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
              <span className="hint">{pol?.roles?.[edit.role]?.windows}</span>
            </div>
            <div className="field" style={{ marginTop: 12 }}><label>Doors</label>
              <label className="switch"><input type="checkbox" checked={edit.defaultDoors} onChange={(e) => setEdit({ ...edit, defaultDoors: e.target.checked })} /><span>Use the role's default doors</span></label>
              {!edit.defaultDoors && (
                <div className="checks">
                  {(pol?.zones || []).map((z) => (
                    <label key={z} className="switch"><input type="checkbox" checked={edit.zones.includes(z)}
                      onChange={(e) => setEdit({ ...edit, zones: e.target.checked ? [...edit.zones, z] : edit.zones.filter((x) => x !== z) })} />
                      <span>{pretty(z)}{(pol?.high_security_zones || []).includes(z) ? ' (high security)' : ''}</span></label>
                  ))}
                </div>
              )}
            </div>
            <div className="demo-row" style={{ marginTop: 12 }}>
              <div className="field"><label>Access valid from</label><input type="date" value={edit.valid_from} onChange={(e) => setEdit({ ...edit, valid_from: e.target.value })} /></div>
              <div className="field"><label>Access valid until</label><input type="date" value={edit.valid_to} onChange={(e) => setEdit({ ...edit, valid_to: e.target.value })} /></div>
            </div>
            <div className="btnrow" style={{ marginTop: 16 }}>
              <button className="btn primary" onClick={save}>Save</button>
              <button className="btn" onClick={() => setEdit(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}

      {qr && (
        <div className="modal" role="dialog" aria-modal="true">
          <div className="modal-card" style={{ textAlign: 'center' }}>
            <div className="modal-head"><span className="cap" style={{ margin: 0 }}>Authenticator for {qr.name}</span><button className="btn" onClick={() => setQr(null)}>Done</button></div>
            <img src={qr.img} alt="Authenticator QR code" width="220" height="220" />
            <p className="hint">Scan with an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password...). It works with no internet.</p>
            <p className="hint">Or type this key: <code>{qr.secret}</code></p>
            <p className="msg warn">This is shown once. Closing this window cannot bring it back; reset to make a new one.</p>
          </div>
        </div>
      )}
    </section>
  );
}
