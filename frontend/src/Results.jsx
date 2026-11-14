import React, { useCallback, useEffect, useState } from 'react';

const pct = (r) => (r && r.rate != null ? `${(r.rate * 100).toFixed(1)}%` : 'n/a');
const ci = (r) => (r && r.ci95 ? `${Math.round(r.ci95[0] * 100)}-${Math.round(r.ci95[1] * 100)}%` : '');
const frac = (r) => (r ? `${r.k}/${r.n}` : '');
const name = (s) => s.replace('_', ' ');

function Group({ title, g }) {
  if (!g) return null;
  return (
    <div className="resgroup">
      <div className="cap">{title}</div>
      <p className="hint">People: {g.participants.join(', ')}. Clips: {g.clips}.</p>
      <div className="tblwrap">
        <table className="tbl">
          <thead><tr><th>Scenario</th><th>Clips</th><th>ALLOW</th><th>VERIFY</th><th>DENY</th><th>Attack accepted (APCER)</th></tr></thead>
          <tbody>
            <tr>
              <td><b>Live person</b></td><td>{g.live.clips}</td><td>{g.live.allow}</td><td>{g.live.verify}</td><td>{g.live.deny}</td>
              <td className="muted">denied: {pct(g.live.bpcer)} ({frac(g.live.bpcer)})</td>
            </tr>
            {Object.entries(g.scenarios).map(([sc, v]) => (
              <tr key={sc}>
                <td>{name(sc)}</td>
                {v.tested ? (
                  <>
                    <td>{v.clips}</td><td>{v.allow}</td><td>{v.verify}</td><td>{v.deny}</td>
                    <td><span className={`pill ${v.allow === 0 ? 'ok' : 'bad'}`}>{pct(v.apcer)}</span> <span className="muted">({frac(v.apcer)}, 95% CI {ci(v.apcer)})</span></td>
                  </>
                ) : <td colSpan="5" className="muted">not tested</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="hint">Real people not immediately allowed (asked for one more step): {pct(g.live.friction_rate)} ({frac(g.live.friction_rate)}).</p>
    </div>
  );
}

export default function Results({ adminOk, headers, active }) {
  const [data, setData] = useState(null);
  const [msg, setMsg] = useState('');

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/admin/results', { headers: headers() });
      if (!r.ok) throw new Error(r.status === 401 ? 'Enter the admin code first.' : 'Could not load results.');
      setData(await r.json()); setMsg('');
    } catch (e) { setMsg(e.message); }
  }, [headers]);

  useEffect(() => { if (adminOk && active) load(); }, [adminOk, active, load]);

  if (!adminOk) return <section className="card pad"><p className="muted">Results are admin-only. Enter the admin code in the Admin card below.</p></section>;
  const lv = data?.liveness, id = data?.identity;

  return (
    <section className="card pad">
      <div className="cap">Measured results</div>
      {msg && <p className="msg bad">{msg}</p>}
      <p className="msg warn" style={{ marginTop: 0 }}>
        Preliminary and descriptive. 3 recorded people, one webcam, phone-photo and phone-video replays only. Printed photos and masks were
        not tested. Repeated clips from one person are correlated, so the intervals are optimistic. These are not certified error rates.
      </p>
      {!data && !msg && <p className="muted">Loading…</p>}
      {data && !lv && !id && <p className="muted">No result files found. Run <code>python eval/iso_report.py</code> and <code>python eval/identity_report.py</code>.</p>}

      {lv && (
        <>
          <h3 className="reshead">Is it a live person? (liveness)</h3>
          <Group title="Held-out person (not used to choose any threshold)" g={lv.held_out_test} />
          <Group title="All recorded people pooled (descriptive)" g={lv.all_people_descriptive} />
          <div className="resgroup">
            <div className="cap">Which checks carry the decision (AUC, {lv.ablation_all_usable.usable_clips} usable clips)</div>
            <div className="tblwrap">
              <table className="tbl">
                <thead><tr><th>Check</th><th>AUC</th><th>Live</th><th>Attack</th></tr></thead>
                <tbody>
                  {Object.values(lv.ablation_all_usable.checks).map((c) => (
                    <tr key={c.label}><td>{c.label}</td><td><span className={`pill ${c.auc >= 0.9 ? 'ok' : ''}`}>{c.auc}</span></td><td>{c.live_clips}</td><td>{c.attack_clips}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="hint">1.0 means the check alone separates live from attack perfectly; 0.5 means it does not separate them at all.</p>
          </div>
        </>
      )}

      {id && (
        <>
          <h3 className="reshead">Is it the right person? (identity)</h3>
          <p className="hint">{id.people.length} people, {id.genuine_attempts} genuine and {id.impostor_attempts} impostor attempts. {id.capture_failures_excluded.length} blurry or unusable captures excluded (the kiosk asks for a recapture).</p>
          <div className="tblwrap">
            <table className="tbl">
              <thead><tr><th>Measure</th><th>Result</th></tr></thead>
              <tbody>
                <tr><td>Wrong person accepted (false accept) at the ALLOW threshold {id.thresholds.allow_needs_at_least}</td><td><span className={`pill ${id.far_at_allow_threshold.k === 0 ? 'ok' : 'bad'}`}>{pct(id.far_at_allow_threshold)}</span> <span className="muted">({frac(id.far_at_allow_threshold)}, 95% CI {ci(id.far_at_allow_threshold)})</span></td></tr>
                <tr><td>Right person not immediately matched (false reject)</td><td>{pct(id.frr_at_allow_threshold)} <span className="muted">({frac(id.frr_at_allow_threshold)}, 95% CI {ci(id.frr_at_allow_threshold)})</span></td></tr>
                <tr><td>Right person denied outright (below {id.thresholds.below_this_is_denied})</td><td>{pct(id.frr_hard_reject)} <span className="muted">({frac(id.frr_hard_reject)})</span></td></tr>
                <tr><td>Face-only lookup: correct person ranked first</td><td>{pct(id.rank1_1toN)} <span className="muted">({frac(id.rank1_1toN)})</span></td></tr>
                <tr><td>Score ranges</td><td className="muted">real person {id.genuine_scores.min}-{id.genuine_scores.max}; impostors {id.impostor_scores.min}-{id.impostor_scores.max}</td></tr>
              </tbody>
            </table>
          </div>
          <p className="hint">{id.caveats.join('. ')}.</p>
        </>
      )}
    </section>
  );
}
