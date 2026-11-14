import React from 'react';
import { CHALLENGE_TEXT } from './lib.js';

// Big, unmistakable step-up cue: shows the actions, counts 3-2-1, then a bar drains while the camera captures.
// (Countdown-then-act pattern adapted from a teammate's kiosk UI.)
const ICON = {
  turn_left: <path d="M40 24H10M22 11 9 24l13 13" />,
  turn_right: <path d="M8 24h30M26 11l13 13-13 13" />,
  blink_twice: <g><path d="M4 24c5-8 12-12 20-12s15 4 20 12c-5 8-12 12-20 12S9 32 4 24z" /><circle cx="24" cy="24" r="5" /></g>,
};

export default function Cue({ cue }) {
  const ready = cue.count > 0;
  const current = cue.steps[Math.max(cue.active, 0)];
  return (
    <div className={`cuebox ${ready ? 'ready' : 'go'}`} aria-live="assertive">
      <div className="cue-eyebrow">{ready ? 'Extra check: get ready' : 'Do it now'}</div>
      <ol className="cue-steps">
        {cue.steps.map((s, i) => (
          <li key={s + i} className={i === cue.active ? 'on' : ''}><span className="n">{i + 1}</span>{CHALLENGE_TEXT[s]}</li>
        ))}
      </ol>
      {ready ? (
        <div className="cue-count">{cue.count}</div>
      ) : (
        <>
          <svg className="cue-icon" viewBox="0 0 48 48" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
            {ICON[current]}
          </svg>
          <div className="cue-bar"><i style={{ animationDuration: `${cue.ms}ms` }} /></div>
        </>
      )}
    </div>
  );
}
