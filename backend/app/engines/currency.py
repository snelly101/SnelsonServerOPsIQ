"""Agent and protection-component currency: how long something may be out of date before it is
reported, and the single verdict used by both the checks and the Endpoint Protection screen.

Tolerances are set per device class under System Settings (``trend_currency``):

    {"server": {"agent_days": 7, "component_hours": 48},
     "workstation": {"agent_days": 7, "component_hours": 48}}
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SourceRecord, SystemSetting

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


def validate(value: Any, stored: dict[str, dict[str, int]] | None = None) -> dict[str, dict[str, int]]:
    """Check a save and return the complete setting. Raises ValueError with a message fit for the user.

    A save changes what it names and nothing else: a class or an allowance that is not sent keeps its
    value in ``stored`` (the current setting, as ``settings()`` returns it), so saving one figure can
    never quietly put every other figure back to its default. Anything that is not understood is
    refused rather than ignored."""
    if not isinstance(value, dict):
        raise ValueError("the allowances must be given per device class (server, workstation)")
    unknown = sorted(str(k) for k in value if k not in CLASSES)
    if unknown:
        raise ValueError(f"unknown device class '{unknown[0]}' (expected server or workstation)")
    out = {c: dict((stored or DEFAULTS).get(c) or DEFAULTS[c]) for c in CLASSES}
    for c in CLASSES:
        if c not in value:
            continue
        given = value[c]
        if not isinstance(given, dict):
            raise ValueError(f"{c} allowances must be an object, e.g. {{\"agent_days\": 7}}")
        unknown = sorted(str(k) for k in given if k not in LIMITS and k != LEGACY_ONLINE)
        if unknown:
            raise ValueError(f"unknown {c} allowance '{unknown[0]}'")
        for k, (lo, hi) in LIMITS.items():
            if k in given:
                v = given[k]
            elif k.endswith("_online_days") and LEGACY_ONLINE in given:
                v = given[LEGACY_ONLINE]
            else:
                continue
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ValueError(f"{c} {k.replace('_', ' ')} must be a whole number between {lo} and {hi}")
            out[c][k] = v
    return out


def allowance_days(cfg: dict[str, dict[str, int]], endpoint_class: Any, kind: str) -> float:
    """``kind``: "agent" or "components". A device Trend has not classed uses the workstation allowance."""
    t = cfg.get(endpoint_class if endpoint_class in CLASSES else "workstation", DEFAULTS["workstation"])
    return float(t["agent_days"]) if kind == "agent" else t["component_hours"] / 24.0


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


def validate_reference(value: Any, stored: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check a save of the entered latest versions and return the complete setting. Raises ValueError.

    As with the allowances, a save changes only what it names: an agent class or a component that is
    not sent keeps its entered version; an empty string clears it (back to the worked-out latest)."""
    from app.engines.checks import version_tuple
    if not isinstance(value, dict):
        raise ValueError("expected the latest versions as {\"agent\": {...}, \"components\": {...}}")
    unknown = sorted(str(k) for k in value if k not in ("agent", "components"))
    if unknown:
        raise ValueError(f"unknown entry '{unknown[0]}' (expected agent and/or components)")
    agent, comps = value.get("agent", {}), value.get("components", {})
    if not isinstance(agent, dict):
        raise ValueError("agent must be an object with a version per device class (server, workstation)")
    if not isinstance(comps, dict):
        raise ValueError("components must be an object of component name to version")
    unknown = sorted(str(k) for k in agent if k not in CLASSES)
    if unknown:
        raise ValueError(f"unknown device class '{unknown[0]}' (expected server or workstation)")
    stored = stored or {}
    out: dict[str, Any] = {"agent": {c: str((stored.get("agent") or {}).get(c) or "").strip() for c in CLASSES},
                           "components": {str(k): str(v) for k, v in (stored.get("components") or {}).items()}}
    for c, raw in agent.items():
        if raw is not None and not isinstance(raw, str):
            raise ValueError(f"{c} agent version must be text, e.g. \"14.0.0.13500\" or \"202610\"")
        v = (raw or "").strip()
        if v and (len(v) > 64 or version_tuple(v) is None):
            raise ValueError(f"{c} agent version must contain a version number, e.g. 14.0.0.13500 or 202610")
        out["agent"][c] = v
    for name, raw in comps.items():
        if raw is not None and not isinstance(raw, str):
            raise ValueError(f"reference version for '{name}' must be text")
        v = (raw or "").strip()
        if not v:
            out["components"].pop(str(name), None)  # cleared: stop comparing this component
            continue
        if len(str(name)) > 200 or len(v) > 64 or version_tuple(v) is None:
            raise ValueError(f"reference version for '{name}' must contain a version number")
        out["components"][str(name)] = v
    if len(out["components"]) > 200:
        raise ValueError("at most 200 component reference versions")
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


# ----------------------------------------------------------------------------- one verdict for checks and screen
# The endpoint-protection checks and the Endpoint Protection screen must agree on which devices are out
# of date, so both ask the two functions below and neither works it out for itself.
#
#   * Trend's own verdict governs. "Up to date" is never a finding, whatever the versions look like.
#   * "Out of date" gets the time allowance, unless the device is further behind the latest version than
#     the class allows - that is evidence it has been out of date for a long time.
#   * The latest version is the one an administrator entered, when there is one. Without one it is the
#     newest release Trend offers (agent); components are then judged on Trend's verdict and time alone.
#   * No verdict from Trend ("unknownVersions"): reported only on the strength of an *entered* version
#     the device is further behind than allowed. A status Trend did not send at all is not assessed.
OUT_OF_DATE = ("recent", "offline", "overdue")


@dataclass(frozen=True)
class Assessment:
    verdict: str  # current | recent | offline | overdue | unknown
    beyond_versions: bool = False  # further behind the latest version than allowed: no time allowance
    by_reference: bool = False  # Trend gave no verdict; out of date on the entered latest version alone
    detail: str = ""


def _class(attrs: dict) -> str:
    return attrs.get("endpoint_class") if attrs.get("endpoint_class") in CLASSES else "workstation"


def component_context(s: Session, instance_id: uuid.UUID | None = None) -> dict[str, Any]:
    """The patterns / engines each endpoint reports, and every version of each seen on the estate.

    ``sets``: Trend agent GUID -> {component name: {version, updated_at, kind}}.
    ``releases``: component name -> the distinct versions seen (how "N releases behind" is counted)."""
    stmt = select(SourceRecord.source_id, SourceRecord.attributes).where(
        SourceRecord.kind == "endpoint_components", SourceRecord.missing_since.is_(None))
    stmt = stmt.where(SourceRecord.instance_id == instance_id) if instance_id is not None \
        else stmt.where(SourceRecord.integration_type == "trend_vision_one")
    sets = {sid: c if isinstance(c := (attrs or {}).get("components"), dict) else {} for sid, attrs in s.execute(stmt)}
    releases: dict[str, set[str]] = {}
    for comps in sets.values():
        for name, c in comps.items():
            if isinstance(c, dict) and c.get("version"):
                releases.setdefault(name, set()).add(c["version"])
    return {"sets": sets, "releases": {n: sorted(v) for n, v in releases.items()}}


def components_against_reference(installed: dict | None, entered: dict[str, str], releases: dict[str, list[str]],
                                 allowed: int) -> tuple[int, int]:
    """(beyond, unknown) among the components with an entered latest version: how many this device has
    further behind than allowed, and how many could not be compared (not reported, or no version)."""
    beyond = unknown = 0
    for name, latest in entered.items():
        mine = ((installed or {}).get(name) or {}).get("version")
        gap = releases_behind(mine, latest, releases.get(name, []))
        if gap is None:
            unknown += 1
        elif gap > allowed:
            beyond += 1
    return beyond, unknown


def _assess(out_of_date: bool | None, reported: bool, entered: bool, beyond: bool, since: datetime | None,
            live: Callable[[], datetime | None], grace_days: float, online_days_: float, now: datetime,
            what: str) -> Assessment:
    by_reference = out_of_date is None and reported and entered and beyond
    if by_reference:
        out_of_date = True
    if out_of_date is not True:
        return Assessment(verdict(out_of_date, None, None, grace_days, now))
    v = verdict(True, since, live(), grace_days, now, long_out_of_date=beyond, online_within_days=online_days_)
    detail = f"further behind the latest {what} than allowed" if beyond else ""
    return Assessment(v, beyond, by_reference, detail)


def assess_agent(attrs: dict, cfg: dict[str, dict[str, int]], ref: dict[str, Any], out_of_date: bool | None,
                 since: datetime | None, live: Callable[[], datetime | None], now: datetime,
                 reported: bool = True) -> Assessment:
    """``out_of_date``: Trend's verdict (True / False / None = none given). ``reported``: Trend sent a
    status at all. ``live``: called only when needed - when the device was last in contact."""
    cls = _class(attrs)
    allowed = cfg.get(cls, DEFAULTS[cls])["agent_versions_behind"]
    installed, entered = attrs.get("agent_version"), ref["agent"].get(cls) or ""
    if entered:
        gap = monthly_releases_behind(installed, entered)
        # where the gap cannot be counted in releases, simply "older than the entered latest"
        beyond = gap > allowed if gap is not None else behind(installed, entered) is True
    else:
        gap = monthly_releases_behind(installed, attrs.get("agent_release_latest"))
        beyond = gap is not None and gap > allowed
    return _assess(out_of_date, reported, bool(entered), beyond, since, live, allowance_days(cfg, cls, "agent"),
                   online_days(cfg, cls, "agent"), now, "agent version")


def assess_components(attrs: dict, cfg: dict[str, dict[str, int]], ref: dict[str, Any], installed: dict | None,
                      releases: dict[str, list[str]], out_of_date: bool | None, since: datetime | None,
                      live: Callable[[], datetime | None], now: datetime, reported: bool = True) -> Assessment:
    """As ``assess_agent``. ``installed``: the components this device reports, or None when not read."""
    cls = _class(attrs)
    entered = ref["components"]
    beyond = bool(entered) and components_against_reference(
        installed, entered, releases, cfg.get(cls, DEFAULTS[cls])["component_versions_behind"])[0] > 0
    return _assess(out_of_date, reported, bool(entered), beyond, since, live, allowance_days(cfg, cls, "components"),
                   online_days(cfg, cls, "components"), now, "component version")
