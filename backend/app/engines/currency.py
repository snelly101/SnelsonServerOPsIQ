"""Agent and protection-component currency: how long something may be out of date before it is
reported, and the single verdict used by both the checks and the Endpoint Protection screen.

Tolerances are set per device class under System Settings (``trend_currency``):

    {"server": {"agent_days": 7, "component_hours": 48},
     "workstation": {"agent_days": 7, "component_hours": 48}}
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.models import SystemSetting

SETTING_KEY = "trend_currency"
CLASSES = ("server", "workstation")
DEFAULTS: dict[str, dict[str, int]] = {c: {"agent_days": 7, "component_hours": 48} for c in CLASSES}
LIMITS = {"agent_days": (0, 365), "component_hours": (0, 8760)}


def settings(s: Session) -> dict[str, dict[str, int]]:
    row = s.get(SystemSetting, SETTING_KEY)
    stored = row.value if row and isinstance(row.value, dict) else {}
    out = {c: dict(DEFAULTS[c]) for c in CLASSES}
    for c in CLASSES:
        for k, (lo, hi) in LIMITS.items():
            v = (stored.get(c) or {}).get(k) if isinstance(stored.get(c), dict) else None
            if isinstance(v, int | float) and not isinstance(v, bool) and lo <= v <= hi:
                out[c][k] = int(v)
    return out


def validate(value: dict) -> dict[str, dict[str, int]]:
    """Raises ValueError with a message fit for the user."""
    out: dict[str, dict[str, int]] = {}
    for c in CLASSES:
        given = value.get(c) if isinstance(value.get(c), dict) else {}
        out[c] = {}
        for k, (lo, hi) in LIMITS.items():
            v = given.get(k, DEFAULTS[c][k])
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ValueError(f"{c} {k.replace('_', ' ')} must be a whole number between {lo} and {hi}")
            out[c][k] = v
    return out


def allowance_days(cfg: dict[str, dict[str, int]], endpoint_class: Any, kind: str) -> float:
    """``kind``: "agent" or "components". A device Trend has not classed uses the workstation allowance."""
    t = cfg.get(endpoint_class if endpoint_class in CLASSES else "workstation", DEFAULTS["workstation"])
    return float(t["agent_days"]) if kind == "agent" else t["component_hours"] / 24.0


def verdict(out_of_date: Any, since: datetime | None, last_live: datetime | None, grace_days: float, now: datetime) -> str:
    """current | recent | offline | overdue | unknown

    recent  - out of date, but for less than the allowance
    offline - out of date for longer, but the device has not been online in that period, so it could
              not have updated (a device with no contact information at all is not excused)
    overdue - out of date for longer than the allowance although it has been online"""
    if out_of_date is None:
        return "unknown"
    if out_of_date is False:
        return "current"
    if since is not None and (now - since).total_seconds() < grace_days * 86400:
        return "recent"
    if last_live is not None and (now - last_live).total_seconds() > grace_days * 86400:
        return "offline"
    return "overdue"
