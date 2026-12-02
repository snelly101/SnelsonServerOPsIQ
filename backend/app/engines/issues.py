"""Issue management engine.

* One persistent issue per fingerprint (check + instance + source object). Re-detection
  updates the issue; it never creates a duplicate.
* Technical state (open / resolved / unknown) is independent of the human workflow state.
* Resolution requires positive evidence: the object was retrieved by a usable collection and
  now evaluates healthy (or no longer applies / is excluded by an audited policy), or an
  explicit audited administrative disposition. Failed, partial-without-the-record, stale or
  disabled collections never resolve anything.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.db import utcnow
from app.models import (
    AcceptedRisk,
    HelpdeskTicket,
    Issue,
    IssueActivity,
    IssueOccurrence,
    IssueTicket,
    SourceRecord,
    SystemSetting,
    User,
)


def fingerprint(check_key: str, instance_id: Any, kind: str, source_id: str) -> str:
    return hashlib.sha256(f"{check_key}|{instance_id}|{kind}|{source_id}".encode()).hexdigest()


def operational_day_start(now: datetime) -> datetime:
    tz = ZoneInfo(get_settings().timezone)
    local = now.astimezone(tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(now.tzinfo)


def classify(issue: Issue, now: datetime | None = None) -> str:
    """Single display classification; severity and workflow remain separately visible."""
    now = now or utcnow()
    if issue.technical_state == "resolved":
        return "resolved"
    if issue.technical_state == "unknown":
        return "unknown"
    if issue.workflow_state != "new":
        return issue.workflow_state
    if issue.recurrence_count > 0 and issue.opened_at >= now - timedelta(days=1):
        return "recurring"
    return "new" if issue.opened_at >= operational_day_start(now) else "existing"


def _activity(s: Session, issue: Issue, action: str, detail: dict | None = None, actor: audit.Actor = audit.SYSTEM) -> None:
    s.add(IssueActivity(issue_id=issue.id, actor_id=actor.id, actor_name=actor.name, action=action,
                        detail=detail or {}, at=utcnow()))


def humanise_minutes(minutes: float) -> str:
    """455020.5 -> '316 days'. Minutes up to 90, hours up to 2 days, then whole days."""
    if minutes < 90:
        n = round(minutes)
        return f"{n} minute{'' if n == 1 else 's'}"
    if minutes < 2880:
        n = round(minutes / 60)
        return f"{n} hour{'' if n == 1 else 's'}"
    n = round(minutes / 1440)
    return f"{n:,} days"


def _title(ev, f) -> str:
    spec = ev.check.spec or {}
    tpl = spec.get("title")
    if tpl and spec.get("value_type") == "age_minutes" and isinstance(f.value, int | float) and not isinstance(f.value, bool):
        # ages are evaluated in minutes; people read them in hours and days
        for unit in ("{value} minutes", "{value} min"):
            tpl = tpl.replace(unit, humanise_minutes(float(f.value)))
    if tpl:
        try:
            return tpl.format(name=f.record.name or f.record.source_id, value=f.value, threshold=f.threshold,
                              instance=ev.instance.name)[:512]
        except (KeyError, IndexError, ValueError):
            pass
    return f"{ev.check.name}: {f.record.name or f.record.source_id}"[:512]


def refresh_age_titles(s: Session) -> int:
    """Re-word the titles of issues that are already open, so a release that changes how ages are
    written takes effect at once instead of waiting for each check's next evaluation. Only the
    wording changes: the stored value, severity and history are untouched."""
    from types import SimpleNamespace

    from app.models import CheckDefinition, IntegrationInstance, SourceRecord
    n = 0
    rows = s.execute(
        select(Issue, CheckDefinition, SourceRecord, IntegrationInstance)
        .join(CheckDefinition, CheckDefinition.id == Issue.check_id)
        .join(SourceRecord, SourceRecord.id == Issue.source_record_id)
        .join(IntegrationInstance, IntegrationInstance.id == Issue.instance_id)
        .where(Issue.technical_state.in_(("open", "unknown")),
               func.jsonb_extract_path_text(CheckDefinition.spec, "value_type") == "age_minutes"))
    for issue, check, rec, inst in rows:
        value = (issue.evidence or {}).get("value")
        if not isinstance(value, int | float) or isinstance(value, bool):
            continue
        title = _title(SimpleNamespace(check=check, instance=inst),
                       SimpleNamespace(record=rec, value=value, threshold=(issue.evidence or {}).get("threshold")))
        if title != issue.title:
            issue.title = title
            n += 1
    return n


def apply_evaluation(s: Session, ev, now: datetime) -> dict[str, int]:
    """Create / update / resolve issues from one check evaluation."""
    from app.engines import notifications

    check, inst = ev.check, ev.instance
    origin = (check.spec or {}).get("origin", "opsiq")
    stats = {"created": 0, "updated": 0, "recurred": 0, "resolved": 0, "unknown": 0}
    open_issues = {
        i.source_record_id: i
        for i in s.execute(select(Issue).where(Issue.check_id == check.id, Issue.instance_id == inst.id,
                                               Issue.technical_state != "resolved")).scalars()
    }
    if ev.state in ("stale",) or ev.evidence.get("data_condition") in ("never", "stale"):
        return stats  # no usable data: leave every issue exactly as it is

    seen: set[int] = set()
    for f in ev.findings:
        rec = f.record
        seen.add(rec.id)
        evidence = {"value": f.value, "threshold": f.threshold, "field": (check.spec or {}).get("field"),
                    "policy": f.policy_source, "run_id": str(ev.run_id) if ev.run_id else None,
                    "collected_at": rec.last_seen_at.isoformat() if rec.last_seen_at else None}
        issue = open_issues.get(rec.id)
        if issue is None:
            fp = fingerprint(check.key, inst.id, rec.kind, rec.source_id)
            issue = s.execute(select(Issue).where(Issue.fingerprint == fp)).scalar_one_or_none()
            if issue is None:
                issue = Issue(
                    fingerprint=fp, check_id=check.id, origin=origin, integration_type=inst.type_key,
                    instance_id=inst.id, source_record_id=rec.id, asset_id=rec.asset_id, title=_title(ev, f),
                    description=check.description, severity=f.severity, technical_state="open",
                    workflow_state="new", first_detected_at=now, last_detected_at=now, opened_at=now,
                    detection_count=1, evidence=evidence, source_url=rec.source_url, in_maintenance=f.in_maintenance)
                s.add(issue)
                s.flush()
                s.add(IssueOccurrence(issue_id=issue.id, at=now, run_id=ev.run_id, event="detected",
                                      severity=f.severity, evidence=evidence))
                _activity(s, issue, "detected", {"severity": f.severity})
                stats["created"] += 1
                notifications.on_issue_event(s, issue, "issue_new", now)
            else:  # previously resolved -> recurring; history retained
                issue.technical_state, issue.workflow_state = "open", "new"
                issue.recurrence_count += 1
                issue.opened_at = issue.last_detected_at = now
                issue.detection_count += 1
                issue.severity, issue.evidence, issue.title = f.severity, evidence, _title(ev, f)
                issue.resolved_at = issue.resolution_method = issue.resolution_note = None
                issue.acknowledged_at = issue.acknowledged_by_id = None
                issue.asset_id, issue.in_maintenance = rec.asset_id, f.in_maintenance
                issue.unknown_reason = None
                s.add(IssueOccurrence(issue_id=issue.id, at=now, run_id=ev.run_id, event="recurred",
                                      severity=f.severity, evidence=evidence))
                _activity(s, issue, "recurred", {"recurrence": issue.recurrence_count})
                stats["recurred"] += 1
                notifications.on_issue_event(s, issue, "issue_recurring", now)
            continue
        # existing open/unknown issue
        if issue.technical_state == "unknown":
            issue.technical_state, issue.unknown_reason = "open", None
            s.add(IssueOccurrence(issue_id=issue.id, at=now, run_id=ev.run_id, event="redetected", severity=f.severity))
        if issue.severity != f.severity:
            s.add(IssueOccurrence(issue_id=issue.id, at=now, run_id=ev.run_id, event="severity_changed",
                                  severity=f.severity, evidence={"from": issue.severity, **evidence}))
            _activity(s, issue, "severity_changed", {"from": issue.severity, "to": f.severity})
            escalated = f.severity == "critical"
            issue.severity = f.severity
            if escalated:
                notifications.on_issue_event(s, issue, "issue_new", now)
        if (issue.evidence or {}).get("run_id") != evidence["run_id"]:
            # count detections per collection, not per periodic re-evaluation of the same data
            issue.last_detected_at = now
            issue.detection_count += 1
        issue.evidence, issue.asset_id, issue.in_maintenance = evidence, rec.asset_id, f.in_maintenance
        issue.title = _title(ev, f)
        stats["updated"] += 1

    resolve_on_absent = bool((check.spec or {}).get("resolve_on_absent"))
    for rec_id, issue in open_issues.items():
        if rec_id in seen:
            continue
        if rec_id in ev.healthy_ids:
            _resolve(s, issue, now, "verified_by_collection",
                     "Source object was collected and now passes the check", ev.run_id)
            stats["resolved"] += 1
        elif rec_id in ev.cleared_ids:
            _resolve(s, issue, now, "no_longer_applicable", ev.cleared_ids[rec_id], ev.run_id)
            stats["resolved"] += 1
        elif rec_id in ev.unknown_ids:
            _unknown(s, issue, now, ev.unknown_ids[rec_id], ev.run_id)
            stats["unknown"] += 1
        else:
            rec = s.get(SourceRecord, rec_id) if rec_id else None
            gone = rec is None or rec.missing_since is not None
            if not gone and check.evaluator == "coverage" and ev.data_complete:
                # still in the source, but no longer in the population this check looks at
                # (the check's scope was narrowed, or the device changed class)
                _resolve(s, issue, now, "no_longer_applicable", "The device is no longer in the scope of this check", ev.run_id)
                stats["resolved"] += 1
                continue
            if gone and resolve_on_absent and ev.data_complete:
                _resolve(s, issue, now, "verified_by_collection",
                         "Alert is no longer reported by the source in a complete collection", ev.run_id)
                stats["resolved"] += 1
            elif gone and check.evaluator == "coverage" and ev.data_complete:
                # A coverage issue says "X is in platform A but not in B". A complete collection of A
                # that no longer contains X is positive evidence that the statement no longer holds.
                _resolve(s, issue, now, "no_longer_applicable",
                         f"The device is no longer present in {inst.name}, so this coverage requirement no longer applies", ev.run_id)
                stats["resolved"] += 1
            elif gone and rec is not None and ev.data_complete and (twin := _live_twin(s, rec)) is not None:
                # The object was replaced by a newer entry with the same name (e.g. a re-registered
                # device). The new entry is evaluated in its own right, so this one is closed.
                _resolve(s, issue, now, "no_longer_applicable",
                         f"Replaced in {inst.name} by a newer entry with the same name (id {twin.source_id}), which is checked in its place", ev.run_id)
                stats["resolved"] += 1
            elif gone:
                _unknown(s, issue, now, "The affected object is no longer returned by the source; "
                                        "the fault cannot be confirmed as fixed", ev.run_id)
                stats["unknown"] += 1
    return stats


def _live_twin(s: Session, rec: SourceRecord) -> SourceRecord | None:
    """A record of the same kind and name, on the same platform instance, that is still present."""
    if not rec.name:
        return None
    from sqlalchemy import func
    return s.execute(select(SourceRecord).where(
        SourceRecord.instance_id == rec.instance_id, SourceRecord.kind == rec.kind, SourceRecord.id != rec.id,
        func.lower(SourceRecord.name) == rec.name.lower(), SourceRecord.missing_since.is_(None)).limit(1)).scalar_one_or_none()


def _resolve(s: Session, issue: Issue, now: datetime, method: str, note: str, run_id: uuid.UUID | None,
             actor: audit.Actor = audit.SYSTEM) -> None:
    issue.technical_state = "resolved"
    issue.resolved_at, issue.resolution_method, issue.resolution_note = now, method, note
    issue.unknown_reason = None
    for ar in s.execute(select(AcceptedRisk).where(AcceptedRisk.issue_id == issue.id, AcceptedRisk.status == "active")).scalars():
        ar.status = "closed"
    s.add(IssueOccurrence(issue_id=issue.id, at=now, run_id=run_id, event="resolved", severity=issue.severity,
                          evidence={"method": method, "note": note}))
    _activity(s, issue, "resolved", {"method": method, "note": note}, actor)


def _unknown(s: Session, issue: Issue, now: datetime, reason: str, run_id: uuid.UUID | None) -> None:
    if issue.technical_state == "unknown" and issue.unknown_reason == reason:
        return
    issue.technical_state, issue.unknown_reason = "unknown", reason
    s.add(IssueOccurrence(issue_id=issue.id, at=now, run_id=run_id, event="unknown", severity=issue.severity,
                          evidence={"reason": reason}))
    _activity(s, issue, "state_unknown", {"reason": reason})


# ----------------------------------------------------------------------------- human workflow
class WorkflowError(ValueError):
    pass


def _actor(user: User) -> audit.Actor:
    return audit.Actor(user.id, user.display_name or user.email)


def acknowledge(s: Session, issue: Issue, user: User, note: str = "") -> None:
    before = {"workflow_state": issue.workflow_state}
    issue.acknowledged_at, issue.acknowledged_by_id = utcnow(), user.id
    if issue.workflow_state == "new":
        issue.workflow_state = "acknowledged"
    _activity(s, issue, "acknowledged", {"note": note}, _actor(user))
    audit.record(s, _actor(user), "issue.acknowledge", "issue", issue.id, before,
                 {"workflow_state": issue.workflow_state, "severity": issue.severity})


def assign(s: Session, issue: Issue, user: User, assignee: User | None) -> None:
    before = {"assigned_to": str(issue.assigned_to_id) if issue.assigned_to_id else None}
    issue.assigned_to_id = assignee.id if assignee else None
    if assignee and issue.workflow_state in ("new", "acknowledged"):
        issue.workflow_state = "assigned"
    _activity(s, issue, "assigned", {"to": assignee.display_name if assignee else None}, _actor(user))
    audit.record(s, _actor(user), "issue.assign", "issue", issue.id, before,
                 {"assigned_to": str(assignee.id) if assignee else None})


def set_workflow(s: Session, issue: Issue, user: User, state: str, suppress_until: datetime | None = None,
                 note: str = "") -> None:
    if state not in ("new", "acknowledged", "assigned", "investigating", "suppressed"):
        raise WorkflowError(f"invalid workflow state '{state}' (use the accepted-risk action for accepted_risk)")
    if state == "suppressed":
        if suppress_until is None or suppress_until <= utcnow():
            raise WorkflowError("temporary suppression requires a future expiry")
        issue.suppressed_until = suppress_until
    else:
        issue.suppressed_until = None
    before = {"workflow_state": issue.workflow_state}
    issue.workflow_state = state
    _activity(s, issue, f"workflow:{state}", {"note": note, "until": suppress_until.isoformat() if suppress_until else None},
              _actor(user))
    audit.record(s, _actor(user), "issue.workflow", "issue", issue.id, before, {"workflow_state": state})


def add_note(s: Session, issue: Issue, user: User, note: str) -> None:
    if not note.strip():
        raise WorkflowError("note is empty")
    _activity(s, issue, "note", {"note": note.strip()}, _actor(user))


def ticket_settings(s: Session) -> dict:
    row = s.get(SystemSetting, "helpdesk")
    return {"number_pattern": r"^[A-Za-z0-9][A-Za-z0-9\-_/#]{1,62}$", "url_template": "", **((row.value or {}) if row else {})}


def link_ticket(s: Session, issues: list[Issue], user: User, number: str, url: str | None = None,
                notes: str = "") -> HelpdeskTicket:
    """Record a helpdesk reference. Deliberately does NOT change technical state or severity."""
    import re

    cfg = ticket_settings(s)
    number = number.strip()
    if not re.match(cfg["number_pattern"], number):
        raise WorkflowError("ticket number does not match the configured format")
    if url and not url.lower().startswith(("https://", "http://")):
        raise WorkflowError("ticket URL must be http(s)")
    if not url and cfg.get("url_template"):
        url = cfg["url_template"].replace("{number}", number)
    t = s.execute(select(HelpdeskTicket).where(HelpdeskTicket.number == number)).scalar_one_or_none()
    if t is None:
        t = HelpdeskTicket(number=number, url=url, logged_by_id=user.id, logged_by_name=user.display_name,
                           notes=notes, logged_at=utcnow())
        s.add(t)
        s.flush()
    for issue in issues:
        if s.get(IssueTicket, (issue.id, t.id)) is None:
            s.add(IssueTicket(issue_id=issue.id, ticket_id=t.id, linked_by_name=user.display_name))
            _activity(s, issue, "ticket_linked", {"number": number, "url": url, "notes": notes}, _actor(user))
            audit.record(s, _actor(user), "issue.ticket_link", "issue", issue.id, None, {"ticket": number})
    return t


def unlink_ticket(s: Session, issue: Issue, user: User, ticket_id: uuid.UUID) -> None:
    link = s.get(IssueTicket, (issue.id, ticket_id))
    if link is not None:
        t = s.get(HelpdeskTicket, ticket_id)
        s.delete(link)
        _activity(s, issue, "ticket_unlinked", {"number": t.number if t else None}, _actor(user))
        audit.record(s, _actor(user), "issue.ticket_unlink", "issue", issue.id, {"ticket": t.number if t else None}, None)


def accept_risk(s: Session, issue: Issue, user: User, reason: str, owner: User | None, expires_at: datetime,
                ticket_number: str | None = None, starts_at: datetime | None = None) -> AcceptedRisk:
    now = utcnow()
    if not reason.strip():
        raise WorkflowError("a reason is required to accept a risk")
    if expires_at <= now:
        raise WorkflowError("expiry must be in the future")
    if issue.technical_state == "resolved":
        raise WorkflowError("issue is already resolved")
    for old in s.execute(select(AcceptedRisk).where(AcceptedRisk.issue_id == issue.id, AcceptedRisk.status == "active")).scalars():
        old.status = "revoked"
    owner = owner or user
    ar = AcceptedRisk(issue_id=issue.id, reason=reason.strip(), owner_id=owner.id, owner_name=owner.display_name,
                      starts_at=starts_at or now, expires_at=expires_at, ticket_number=ticket_number,
                      created_by_name=user.display_name)
    s.add(ar)
    issue.workflow_state = "accepted_risk"
    _activity(s, issue, "risk_accepted", {"reason": reason, "expires_at": expires_at.isoformat(),
                                          "owner": owner.display_name}, _actor(user))
    audit.record(s, _actor(user), "issue.accept_risk", "issue", issue.id, None,
                 {"reason": reason, "expires_at": expires_at.isoformat(), "owner": owner.display_name,
                  "ticket": ticket_number})
    return ar


def revoke_risk(s: Session, issue: Issue, user: User) -> None:
    for ar in s.execute(select(AcceptedRisk).where(AcceptedRisk.issue_id == issue.id, AcceptedRisk.status == "active")).scalars():
        ar.status = "revoked"
    if issue.workflow_state == "accepted_risk":
        issue.workflow_state = "investigating"
    _activity(s, issue, "risk_revoked", {}, _actor(user))
    audit.record(s, _actor(user), "issue.revoke_risk", "issue", issue.id, None, None)


def administrative_resolve(s: Session, issue: Issue, user: User, note: str) -> None:
    """Explicit, audited disposition (e.g. device decommissioned). Recurs if detected again."""
    if not note.strip():
        raise WorkflowError("a justification is required for an administrative resolution")
    before = {"technical_state": issue.technical_state}
    _resolve(s, issue, utcnow(), "administrative", note.strip(), None, _actor(user))
    audit.record(s, _actor(user), "issue.administrative_resolve", "issue", issue.id, before,
                 {"technical_state": "resolved", "note": note})


def exclude_from_check(s: Session, targets: list[Issue], user: User, reason: str, owner_name: str = "",
                       expires_at: datetime | None = None) -> dict[str, Any]:
    """Create an audited exclusion from an issue: "this device is not required to pass this check".

    The exclusion targets the issue's asset (or its source object when it has no asset). For
    endpoint-protection and backup coverage it uses the matching exclusion kind, so the device is
    exempt from that requirement as a whole; for any other check it is limited to that one check.
    The issue is closed at once as excluded by policy and re-opens only if the exclusion ends
    while the fault is still present."""
    from app.engines.checks import KIND_CHECK_HINTS
    from app.models import CheckDefinition, Exclusion

    if len(reason.strip()) < 3:
        raise WorkflowError("a reason is required to exclude a device from a check")
    now = utcnow()
    if expires_at is not None and expires_at <= now:
        raise WorkflowError("expiry must be in the future")
    owner_name = owner_name.strip() or user.display_name
    done, skipped = 0, []
    for issue in targets:
        check = s.get(CheckDefinition, issue.check_id) if issue.check_id else None
        if check is None or (issue.asset_id is None and issue.source_record_id is None):
            skipped.append({"id": str(issue.id), "reason": "this issue is not tied to a check on a device or object"})
            continue
        kind, check_keys = "other", [check.key]
        for k in ("no_endpoint_protection_required", "no_backup_required"):
            if any(h in check.key for h in KIND_CHECK_HINTS[k]) and check.evaluator == "coverage":
                kind, check_keys = k, []
        ex = Exclusion(kind=kind, asset_id=issue.asset_id,
                       source_record_id=None if issue.asset_id else issue.source_record_id, check_keys=check_keys,
                       reason=reason.strip(), owner_name=owner_name, expires_at=expires_at, created_by_name=user.display_name)
        s.add(ex)
        s.flush()
        audit.record(s, _actor(user), "exclusion.create", "exclusion", ex.id, None,
                     {"kind": kind, "check": check.key, "issue": str(issue.id), "asset_id": str(issue.asset_id) if issue.asset_id else None,
                      "reason": ex.reason, "owner": owner_name, "expires_at": expires_at.isoformat() if expires_at else None})
        _activity(s, issue, "excluded_from_check", {"reason": ex.reason, "owner": owner_name, "kind": kind,
                                                    "expires_at": expires_at.isoformat() if expires_at else None}, _actor(user))
        if issue.technical_state != "resolved":
            _resolve(s, issue, now, "no_longer_applicable", f"excluded by policy ({kind}): {ex.reason}", None, _actor(user))
        done += 1
    return {"done": done, "skipped": skipped}


def expire_sweep(s: Session, now: datetime | None = None) -> dict[str, int]:
    """Return expired accepted risks and suppressions to the active investigation queue."""
    from app.engines import notifications

    now = now or utcnow()
    out = {"risks_expired": 0, "suppressions_expired": 0}
    for ar in s.execute(select(AcceptedRisk).where(AcceptedRisk.status == "active", AcceptedRisk.expires_at <= now)).scalars():
        ar.status = "expired"
        issue = s.get(Issue, ar.issue_id)
        if issue and issue.technical_state != "resolved" and issue.workflow_state == "accepted_risk":
            issue.workflow_state = "investigating"
            _activity(s, issue, "risk_expired", {"expired_at": ar.expires_at.isoformat()})
            audit.record(s, audit.SYSTEM, "issue.accepted_risk_expired", "issue", issue.id,
                         {"workflow_state": "accepted_risk"}, {"workflow_state": "investigating"})
            notifications.on_issue_event(s, issue, "accepted_risk_expiry", now)
        out["risks_expired"] += 1
    for issue in s.execute(select(Issue).where(Issue.workflow_state == "suppressed", Issue.suppressed_until <= now)).scalars():
        issue.workflow_state, issue.suppressed_until = "investigating", None
        _activity(s, issue, "suppression_expired", {})
        out["suppressions_expired"] += 1
    return out
