export const CHALLENGE_TEXT = {
  turn_left: 'Turn your head to YOUR LEFT',
  turn_right: 'Turn your head to YOUR RIGHT',
  blink_twice: 'Blink twice',
};

const REASON_TEXT = {
  'quality:no_face': 'No face found: step in front of the camera',
  'quality:too_far': 'Move closer',
  'quality:too_close': 'Move back a little',
  'quality:blurry': 'Image is blurry: hold still',
  'quality:too_dark': 'Too dark: face a light',
  'quality:too_bright': 'Too bright / glare',
  'quality:multiple_faces': 'Only one person in view please',
  'quality:head_turned': 'Look straight at the camera',
  'quality:face_cut_off': 'Keep your whole face in the oval',
  'liveness:no_motion_evidence': 'No natural movement detected',
  'liveness:low_confidence': 'Liveness confidence is low',
  'identity:low_confidence': 'Identity confidence is low',
  'identity:ambiguous': 'Identity could not be told apart clearly',
  'identity:no_match': 'Face does not match',
  'identity:inconsistent_faces': 'Face changed during capture',
  'session:slow_capture': 'Capture was too slow: please try again',
  'session:bad_timestamps': 'Invalid capture timing',
  'spoof:frozen_or_injected_frames': 'Frozen or injected video',
  'spoof:flat_surface_motion': 'Flat surface detected (photo or screen)',
  'spoof:antispoof_model': 'Anti-spoof model flagged a presentation attack',
  'spoof:low_liveness': 'Liveness score too low',
  'session:invalid_or_replayed': 'Session invalid or replayed',
  'stepup:locked_out': 'Too many failed attempts: locked out',
  stepup_challenge_passed: 'Challenge passed',
  live_and_identity_match: 'Live person, identity matches',
};
REASON_TEXT['stepup_challenge_passed'] = 'Challenge passed';
REASON_TEXT['schedule_exception_verified'] = 'Extra verification passed for this schedule exception';
REASON_TEXT['offline:challenge_required'] = 'Offline mode: an active challenge is required before entry';
REASON_TEXT['offline:cache_stale'] = 'Offline data is too old to trust: access denied';
export const reasonText = (r) => {
  if (REASON_TEXT[r]) return REASON_TEXT[r];
  if (r.startsWith('schedule:')) { const t = r.slice(9); return 'Schedule: ' + t.charAt(0).toUpperCase() + t.slice(1); }
  return r.replace(/[:_]/g, ' ');
};


Object.assign(REASON_TEXT, {
  totp_ok: 'Authenticator code accepted',
  totp_failed: 'Wrong or already-used authenticator code',
  otp_ok: 'Emailed code accepted',
  otp_failed: 'Wrong emailed code',
  'liveness:antispoof_below_gate': 'Liveness confidence is below the entry threshold: extra check needed',
});
