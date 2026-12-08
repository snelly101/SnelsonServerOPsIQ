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
# component_versions_behind: how many releases behind the latest a pattern / engine may be before the
# device is shown as behind ("N-2" = 2). Releases are the distinct versions seen across the estate.
DEFAULTS: dict[str, dict[str, int]] = {c: {"agent_days": 7, "component_hours": 48, "component_versions_behind": 2,
                                           "agent_versions_behind": 2, "agent_online_days": 7, "component_online_days": 7}
                                       for c in CLASSES}
# agent_online_days / component_online_days: a device counts as online - able to have updated - if its security or RMM agent has been
# in contact within this many days. Devices not online in that time are "offline" and are not reported.
LIMITS = {"agent_days": (0, 365), "component_hours": (0, 8760), "component_versions_behind": (0, 50),
          "agent_versions_behind": (0, 24), "agent_online_days": (1, 365), "component_online_days": (1, 365)}
LEGACY_ONLINE = "online_days"  # one value for both, saved by an earlier release: used where a new one is absent


def settings(s: Session) -> dict[str, dict[str, int]]:
    row = s.get(SystemSetting, SETTING_KEY)
    stored = row.value if row and isinstance(row.value, dict) else {}
    out = {c: dict(DEFAULTS[c]) for c in CLASSES}
    for c in CLASSES:
        for k, (lo, hi) in LIMITS.items():
            given = stored.get(c) if isinstance(stored.get(c), dict) else {}
            v = given.get(k, given.get(LEGACY_ONLINE) if k.endswith("_online_days") else None)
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
            v = given.get(k, given.get(LEGACY_ONLINE, DEFAULTS[c][k]) if k.endswith("_online_days") else DEFAULTS[c][k])
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ValueError(f"{c} {k.replace('_', ' ')} must be a whole number between {lo} and {hi}")
            out[c][k] = v
    return out


def allowance_days(cfg: dict[str, dict[str, int]], endpoint_class: Any, kind: str) -> float:
    """``kind``: "agent" or "components". A device Trend has not classed uses the workstation allowance."""
    t = cfg.get(endpoint_class if endpoint_class in CLASSES else "workstation", DEFAULTS["workstation"])
    return float(t["agent_days"]) if kind == "agent" else t["component_hours"] / 24.0


def agent_beyond_version_allowance(attrs: dict, cfg: dict[str, dict[str, int]]) -> bool:
    """The installed agent is more releases behind the newest Trend offers than the class allows."""
    cls = attrs.get("endpoint_class") if attrs.get("endpoint_class") in CLASSES else "workstation"
    gap = monthly_releases_behind(attrs.get("agent_version"), attrs.get("agent_release_latest"))
    return gap is not None and gap > cfg.get(cls, DEFAULTS[cls])["agent_versions_behind"]


def online_days(cfg: dict[str, dict[str, int]], endpoint_class: Any, kind: str) -> float:
    """``kind``: "agent" or "components" - each has its own online window."""
    t = cfg.get(endpoint_class if endpoint_class in CLASSES else "workstation", DEFAULTS["workstation"])
    return float(t["agent_online_days" if kind == "agent" else "component_online_days"])


def verdict(out_of_date: Any, since: datetime | None, last_live: datetime | None, grace_days: float, now: datetime,
            long_out_of_date: bool = False, online_within_days: float | None = None) -> str:
    """current | recent | offline | overdue | unknown

    recent  - out of date, but for less than the allowance
    offline - out of date for longer, but the device has not been online in that period, so it could
              not have updated (a device with no contact information at all is not excused)
    overdue - out of date for longer than the allowance although it has been online"""
    if out_of_date is None:
        return "unknown"
    if out_of_date is False:
        return "current"
    # ``since`` is when OpsIQ first *saw* it out of date, which can be long after it went out of date.
    # Hard evidence that it has been out of date for a long time (many releases behind) overrides it.
    if not long_out_of_date and since is not None and (now - since).total_seconds() < grace_days * 86400:
        return "recent"
    window = grace_days if online_within_days is None else online_within_days
    if last_live is not None and (now - last_live).total_seconds() > window * 86400:
        return "offline"
    return "overdue"


# ----------------------------------------------------------------------------- reference versions
# Trend publishes no "latest version" to compare against, so the latest is entered by an
# administrator: one agent version per device class, and a version for any pattern / engine they
# want compared. Nothing is compared for a component without an entered reference.
REFERENCE_KEY = "trend_reference_versions"


def reference(s: Session) -> dict[str, Any]:
    row = s.get(SystemSetting, REFERENCE_KEY)
    v = row.value if row and isinstance(row.value, dict) else {}
    agent = v.get("agent") if isinstance(v.get("agent"), dict) else {}
    comps = v.get("components") if isinstance(v.get("components"), dict) else {}
    return {"agent": {c: str(agent.get(c) or "").strip() for c in CLASSES},
            "components": {str(k): str(x).strip() for k, x in comps.items() if str(x or "").strip()}}


def validate_reference(value: dict) -> dict[str, Any]:
    from app.engines.checks import version_tuple
    agent = value.get("agent") if isinstance(value.get("agent"), dict) else {}
    comps = value.get("components") if isinstance(value.get("components"), dict) else {}
    if len(comps) > 200:
        raise ValueError("at most 200 component reference versions")
    out: dict[str, Any] = {"agent": {}, "components": {}}
    for c in CLASSES:
        v = str(agent.get(c) or "").strip()
        if v and (len(v) > 64 or version_tuple(v) is None):
            raise ValueError(f"{c} agent version must contain a version number, e.g. 14.0.0.13500 or 202610")
        out["agent"][c] = v
    for name, v in comps.items():
        v = str(v or "").strip()
        if not v:
            continue  # cleared: stop comparing this component
        if len(str(name)) > 200 or len(v) > 64 or version_tuple(v) is None:
            raise ValueError(f"reference version for '{name}' must contain a version number")
        out["components"][str(name)] = v
    return out


def releases_behind(installed: Any, latest: Any, releases: list[str]) -> int | None:
    """How many known releases lie between ``installed`` and ``latest`` (0 = on the latest or newer).
    ``releases`` are the distinct versions of the component seen on the estate. None = cannot tell."""
    from app.engines.checks import version_tuple
    a, b = version_tuple(installed), version_tuple(latest)
    if a is None or b is None:
        return None
    if a >= b:
        return 0
    newer = {t for v in releases if (t := version_tuple(v)) is not None and a < t <= b} | {b}
    return len(newer)


def monthly_releases_behind(installed: Any, latest: Any) -> int | None:
    """Trend names agent releases by month (202610, 202612). Both in that form -> months apart (never
    negative). Anything else -> None: the gap cannot be counted."""
    def ym(v: Any) -> int | None:
        s = str(v or "").strip()
        if len(s) == 6 and s.isdigit() and 2000 <= int(s[:4]) <= 2100 and 1 <= int(s[4:]) <= 12:
            return int(s[:4]) * 12 + int(s[4:])
        return None
    a, b = ym(installed), ym(latest)
    return None if a is None or b is None else max(b - a, 0)


def behind(installed: Any, latest: Any) -> bool | None:
    """True when ``installed`` is older than the entered ``latest``; None when either is unknown."""
    from app.engines.checks import version_tuple
    a, b = version_tuple(installed), version_tuple(latest)
    if a is None or b is None or not str(latest or "").strip():
        return None
    if not any(a):
        return None  # "0.0.0.0": the platform has no version for this device - unknown, not "very old"
    if (len(a) == 1) != (len(b) == 1):
        return None  # a monthly release (202612) and a build number (14.0.0.1) cannot be compared
    return a < b
