"""Context-aware access policy: cross-reference a verified person with the campus access schedule.

Status meanings (see apply_policy in main.py):
  permit       inside an allowed window for this zone            -> ALLOW may stand
  grace        just outside a window (within grace_minutes)      -> STEP-UP verification
  exception    role that always needs extra proof (visitor)      -> STEP-UP verification
  unknown      policy data missing or unreadable                 -> STEP-UP (never ALLOW on its own)
  outside      outside hours, campus closed, or access expired   -> DENY
  high_security in-schedule but a high-security door            -> STEP-UP always (closed while offline)
  zone_denied  this role may not use this door                   -> DENY

The clock is the SERVER's (never the kiosk's), in a fixed UTC offset so no tz database is needed.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

DAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
STEPUP = {"grace", "exception", "unknown", "high_security"}
HIGH_DEFAULT = ["lab", "server-room"]
DENY = {"outside", "zone_denied"}


@dataclass
class Verdict:
    status: str
    reason: str
    role: str | None = None
    zone: str | None = None
    window: str | None = None
    now: str | None = None
    extra: dict = field(default_factory=dict)

    def public(self) -> dict:
        return {"status": self.status, "reason": self.reason, "role": self.role, "zone": self.zone,
                "window": self.window, "now": self.now}


def now_local(cfg: dict, override: dt.datetime | None = None) -> dt.datetime:
    if override is not None:
        return override
    tz = dt.timezone(dt.timedelta(minutes=cfg["policy"]["tz_offset_minutes"]))
    return dt.datetime.now(tz)


def _mins(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def describe(windows: list[dict]) -> str:
    if not windows:
        return "no standing access window"
    parts = []
    for w in windows:
        days = sorted(set(w.get("days", [])))
        if days == list(range(7)):
            d = "Every day"
        elif days and days == list(range(days[0], days[-1] + 1)):
            d = DAY[days[0]] if len(days) == 1 else f"{DAY[days[0]]}-{DAY[days[-1]]}"
        else:
            d = ",".join(DAY[x] for x in days)
        parts.append(f"{d} {w['start']}-{w['end']}")
    return "; ".join(parts)


def effective(person: dict | None, cfg: dict) -> tuple[str, dict]:
    """Role + effective rules (person overrides win over role defaults)."""
    pol = cfg["policy"]
    role = (person or {}).get("role") or pol["default_role"]
    base = dict(pol["roles"].get(role) or {})
    over = (person or {}).get("policy") or {}
    return role, {**base, **{k: v for k, v in over.items() if v is not None}}


def evaluate(person: dict | None, zone: str | None, now: dt.datetime, cfg: dict) -> Verdict:
    pol = cfg["policy"]
    zone = zone or pol["default_zone"]
    stamp = now.strftime("%a %d %b %H:%M")
    if person is None:
        return Verdict("unknown", "no person record", zone=zone, now=stamp)
    try:
        role, rules = effective(person, cfg)
        windows = rules.get("windows", [])
        win_txt = describe(windows)
        v = lambda status, reason: Verdict(status, reason, role=role, zone=zone, window=win_txt, now=stamp)  # noqa: E731

        # validity dates are compared as dates (never as text); one that cannot be read denies (fail closed)
        try:
            vf = dt.date.fromisoformat(rules["valid_from"]) if rules.get("valid_from") else None
            vt = dt.date.fromisoformat(rules["valid_to"]) if rules.get("valid_to") else None
        except (TypeError, ValueError):
            return v("outside", "access validity dates are unreadable")
        if vf and now.date() < vf:
            return v("outside", f"access starts {vf.isoformat()}")
        if vt and now.date() > vt:
            return v("outside", f"access expired {vt.isoformat()}")

        zones = rules.get("zones", ["*"])
        if "*" not in zones and zone not in zones:
            return v("zone_denied", f"{role} access does not include {zone.replace('-', ' ')}")

        if role != "admin" and now.date().isoformat() in pol.get("closed_dates", []):
            return v("outside", "campus closed today")

        if rules.get("exception"):
            return v("exception", f"{role} access needs extra verification")

        if not windows:
            return v("outside", "no access window assigned")

        wd, minute = now.weekday(), now.hour * 60 + now.minute
        best_gap = None
        for w in windows:
            if wd not in w.get("days", []):
                continue
            start, end = _mins(w["start"]), _mins(w["end"])
            if start <= minute <= end:
                if zone in pol.get("high_security_zones", HIGH_DEFAULT):
                    return v("high_security", "high-security door: extra verification required")
                return v("permit", "inside permitted hours")
            gap = start - minute if minute < start else minute - end
            best_gap = gap if best_gap is None else min(best_gap, gap)
        if best_gap is not None and best_gap <= pol["grace_minutes"]:
            return v("grace", f"{best_gap} min outside permitted hours")
        return v("outside", f"outside permitted hours ({win_txt})")
    except Exception as e:  # noqa: BLE001  fail safe: unreadable policy never allows by itself
        return Verdict("unknown", f"policy error: {type(e).__name__}", zone=zone, now=stamp)
