"""Notification engine: rules -> deliveries (email / Microsoft Teams Workflows).

Alert-fatigue controls: a delivery is keyed by (rule, dedupe_key); the same unchanged
subject is not re-sent within the rule's cooldown. Issue notifications fire on *transitions*
(new, recurring, escalation to critical) - never on every 15 minute re-detection.
Maintenance windows suppress sending (recorded as ``suppressed_maintenance``) without
altering health.
"""
from __future__ import annotations

import smtplib
import ssl
import uuid
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
import structlog
from croniter import croniter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import decrypt_secrets
from app.core.db import utcnow
from app.models import (
    CollectionRun,
    IntegrationInstance,
    Issue,
    NotificationChannel,
    NotificationDelivery,
    NotificationRule,
)

log = structlog.get_logger("notifications")

EVENT_TYPES = {
    "issue_new_critical": "New critical issues", "issue_new_warning": "New warnings",
    "issue_recurring": "Recurring issues", "issue_escalation": "Issue escalation",
    "collection_failed": "Failed collections", "data_stale": "Stale integration data",
    "inventory_change": "Significant inventory changes", "backup_failure": "Backup failures",
    "missing_security_coverage": "Missing security coverage", "certificate_expiry": "Expiring certificates",
    "subscription_expiry": "Expiring subscriptions", "accepted_risk_expiry": "Accepted risk expiry",
    "issues_without_ticket": "Issues without helpdesk tickets", "daily_report": "Daily report generation",
    "daily_review_incomplete": "Daily review not completed", "test": "Test notification",
}
SEV_RANK = {"info": 0, "warning": 1, "critical": 2}
MAX_ATTEMPTS = 5


def emit(s: Session, event_type: str, subject: str, body: dict[str, Any], dedupe_key: str,
         severity: str = "info", integration_type: str | None = None, in_maintenance: bool = False,
         now: datetime | None = None, only_rule: NotificationRule | None = None,
         channels_override: list | None = None) -> int:
    now = now or utcnow()
    rules = [only_rule] if only_rule else list(s.execute(
        select(NotificationRule).where(NotificationRule.enabled.is_(True))).scalars())
    created = 0
    for rule in rules:
        if event_type not in (rule.event_types or []) and only_rule is None:
            continue
        if SEV_RANK.get(severity, 0) < SEV_RANK.get(rule.min_severity, 0) and event_type.startswith("issue"):
            continue
        if rule.integration_types and integration_type and integration_type not in rule.integration_types:
            continue
        recent = s.execute(select(NotificationDelivery.id).where(
            NotificationDelivery.rule_id == rule.id, NotificationDelivery.dedupe_key == dedupe_key,
            NotificationDelivery.status != "suppressed_maintenance",
            NotificationDelivery.created_at > now - timedelta(minutes=rule.cooldown_minutes)).limit(1)).first()
        if recent and event_type != "test":
            continue
        for cid in channels_override or rule.channel_ids or []:
            ch = s.get(NotificationChannel, uuid.UUID(str(cid)))
            if ch is None or not ch.enabled:
                continue
            status = "suppressed_maintenance" if in_maintenance else ("digest_queued" if rule.mode == "digest" else "pending")
            s.add(NotificationDelivery(rule_id=rule.id, channel_id=ch.id, channel_name=ch.name, event_type=event_type,
                                       dedupe_key=dedupe_key, subject=subject[:512],
                                       body={**body, "severity": severity}, status=status, created_at=now,
                                       next_attempt_at=now if status == "pending" else None))
            created += 1
    return created


def _issue_body(issue: Issue) -> dict:
    s = get_settings()
    return {"issue_ref": f"ISS-{issue.ref}", "title": issue.title, "severity": issue.severity,
            "integration": issue.integration_type, "first_detected": issue.first_detected_at.isoformat(),
            "url": f"{s.public_url}/issues/{issue.id}"}


def _topic_events(issue: Issue, check_key: str) -> list[str]:
    out = []
    k = check_key.lower()
    if issue.integration_type == "veeam_vbr" or "backup" in k:
        out.append("backup_failure")
    if k.startswith("coverage.") and "protection" in k:
        out.append("missing_security_coverage")
    if "certificate" in k or "cert_" in k:
        out.append("certificate_expiry")
    if "licence" in k or "license" in k or "subscription" in k:
        out.append("subscription_expiry")
    return out


def on_issue_event(s: Session, issue: Issue, kind: str, now: datetime) -> None:
    from app.models import CheckDefinition

    check_key = ""
    if issue.check_id:
        c = s.get(CheckDefinition, issue.check_id)
        check_key = c.key if c else ""
    if kind == "issue_new":
        events = ["issue_new_critical" if issue.severity == "critical" else "issue_new_warning", *_topic_events(issue, check_key)]
    else:
        events = [kind]
    label = {"issue_recurring": "Recurring", "accepted_risk_expiry": "Accepted risk expired"}.get(kind, "New")
    for ev in events:
        emit(s, ev, f"[{issue.severity.upper()}] {label}: {issue.title}", _issue_body(issue),
             dedupe_key=f"issue:{issue.id}:{ev}:{issue.recurrence_count}:{issue.severity}", severity=issue.severity,
             integration_type=issue.integration_type, in_maintenance=issue.in_maintenance, now=now)


def on_run_finished(s: Session, run_id: uuid.UUID) -> None:
    run = s.get(CollectionRun, run_id)
    inst = s.get(IntegrationInstance, run.instance_id)
    if run.status in ("failed", "abandoned"):
        emit(s, "collection_failed", f"Collection failed: {inst.name} / {run.category}",
             {"instance": inst.name, "category": run.category, "error": f"{run.error_class}: {run.error_message}"},
             dedupe_key=f"collection_failed:{inst.id}:{run.category}", severity="warning",
             integration_type=inst.type_key)
    elif run.is_full and run.previous_count and run.status in ("success", "partial"):
        pct = (run.unique_count - run.previous_count) * 100.0 / run.previous_count
        if abs(pct) > inst.count_change_tolerance_pct:
            emit(s, "inventory_change", f"Inventory changed {pct:+.1f}%: {inst.name} / {run.category}",
                 {"instance": inst.name, "category": run.category, "previous": run.previous_count,
                  "current": run.unique_count}, dedupe_key=f"inventory_change:{inst.id}:{run.category}",
                 severity="warning", integration_type=inst.type_key)


def escalation_sweep(s: Session, now: datetime | None = None) -> int:
    """Critical issues still unacknowledged after a rule's escalation period."""
    now = now or utcnow()
    n = 0
    for rule in s.execute(select(NotificationRule).where(NotificationRule.enabled.is_(True),
                                                         NotificationRule.escalate_after_minutes.is_not(None))).scalars():
        cutoff = now - timedelta(minutes=rule.escalate_after_minutes)
        q = select(Issue).where(Issue.technical_state == "open", Issue.severity == "critical",
                                Issue.workflow_state == "new", Issue.opened_at <= cutoff)
        for issue in s.execute(q).scalars():
            n += emit(s, "issue_escalation", f"[ESCALATION] Unacknowledged critical issue: {issue.title}",
                      _issue_body(issue), dedupe_key=f"escalation:{issue.id}:{issue.recurrence_count}",
                      severity="critical", integration_type=issue.integration_type, in_maintenance=issue.in_maintenance,
                      now=now, only_rule=rule, channels_override=rule.escalation_channel_ids or rule.channel_ids)
    return n


# ----------------------------------------------------------------------------- transports
class DeliveryError(Exception):
    pass


def validate_teams_url(url: str) -> None:
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not any(host.endswith(sfx) for sfx in get_settings().teams_webhook_host_suffixes):
        raise DeliveryError("Teams workflow URL must be https and on an approved Microsoft host "
                            "(OPSIQ_TEAMS_WEBHOOK_HOST_SUFFIXES)")


def _lines(body: dict) -> list[tuple[str, str]]:
    return [(k.replace("_", " ").title(), str(v)) for k, v in body.items()
            if k not in ("items", "url", "snapshot_id") and v is not None]


def send_email(recipients: list[str], subject: str, body: dict, attachments: list[tuple[str, bytes, str]] | None = None) -> None:
    cfg = get_settings()
    if not cfg.smtp_host:
        raise DeliveryError("SMTP is not configured (OPSIQ_SMTP_HOST)")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg.smtp_from, ", ".join(recipients), subject
    text = [subject, ""] + [f"{k}: {v}" for k, v in _lines(body)]
    for item in body.get("items", []):
        text.append(f" - {item}")
    if body.get("url"):
        text += ["", f"Open in S.A.M.: {body['url']}"]
    msg.set_content("\n".join(text))
    for name, data, mime in attachments or []:
        main, sub = mime.split("/", 1)
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    try:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30) as smtp:
            if cfg.smtp_starttls:
                ctx = ssl.create_default_context(cafile=cfg.ca_bundle or None)
                smtp.starttls(context=ctx)
            if cfg.smtp_username:
                smtp.login(cfg.smtp_username, cfg.smtp_password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        raise DeliveryError(f"SMTP delivery failed: {type(e).__name__}: {e}") from e


def send_teams(url: str, subject: str, body: dict, transport: httpx.BaseTransport | None = None) -> None:
    """Posts an Adaptive Card to a Teams *Workflows* (Power Automate) webhook - the supported
    replacement for retired Office 365 connectors."""
    validate_teams_url(url)
    card = {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
                "body": [
                    {"type": "TextBlock", "text": "SnelsonServer S.A.M.", "size": "Small", "isSubtle": True},
                    {"type": "TextBlock", "text": subject, "weight": "Bolder", "wrap": True},
                    {"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in _lines(body)][:12]},
                    *([{"type": "TextBlock", "wrap": True, "text": "\n".join(f"- {i}" for i in body["items"][:15])}]
                      if body.get("items") else []),
                ],
                "actions": [{"type": "Action.OpenUrl", "title": "Open in S.A.M.", "url": body["url"]}] if body.get("url") else [],
            },
        }],
    }
    try:
        with httpx.Client(timeout=20, transport=transport, follow_redirects=False) as c:
            r = c.post(url, json=card)
    except httpx.HTTPError as e:
        raise DeliveryError(f"Teams delivery failed: {type(e).__name__}") from e
    if r.status_code >= 300:
        raise DeliveryError(f"Teams workflow returned HTTP {r.status_code}")


def _send(ch: NotificationChannel, subject: str, body: dict) -> None:
    if ch.type == "email":
        attachments = None
        if body.get("snapshot_id"):  # daily report: attach the PDF rendered from the frozen snapshot
            import uuid as _uuid

            from app.core.db import session_scope
            from app.engines import reporting
            from app.models import DailySnapshot
            with session_scope() as s:
                snap = s.get(DailySnapshot, _uuid.UUID(body["snapshot_id"]))
                if snap is not None:
                    attachments = [(f"sam-daily-report-{snap.operational_date}.pdf", reporting.snapshot_pdf(snap), "application/pdf")]
        send_email(list(ch.config.get("recipients", [])), subject, body, attachments)
    elif ch.type == "teams":
        send_teams(decrypt_secrets(ch.secret_encrypted).get("url", ""), subject, body)
    else:
        raise DeliveryError(f"unknown channel type {ch.type}")


def deliver_pending(s: Session, now: datetime | None = None, sender=_send) -> dict[str, int]:
    now = now or utcnow()
    out = {"sent": 0, "failed": 0, "dead": 0}
    q = select(NotificationDelivery).where(
        NotificationDelivery.status.in_(("pending", "failed")), NotificationDelivery.next_attempt_at <= now
    ).order_by(NotificationDelivery.id).limit(200).with_for_update(skip_locked=True)
    for d in s.execute(q).scalars():
        ch = s.get(NotificationChannel, d.channel_id) if d.channel_id else None
        d.attempts += 1
        try:
            if ch is None or not ch.enabled:
                raise DeliveryError("channel no longer exists or is disabled")
            sender(ch, d.subject, d.body)
        except Exception as e:  # noqa: BLE001 - delivery failures are recorded and retried
            d.last_error = str(e)[:1000]
            if d.attempts >= MAX_ATTEMPTS:
                d.status = "dead"
                out["dead"] += 1
            else:
                d.status = "failed"
                d.next_attempt_at = now + timedelta(minutes=2 ** d.attempts)
                out["failed"] += 1
        else:
            d.status, d.sent_at, d.last_error = "sent", now, None
            out["sent"] += 1
    return out


def digest_sweep(s: Session, now: datetime | None = None) -> int:
    """Roll queued digest items into one message per rule+channel when the digest is due."""
    now = now or utcnow()
    n = 0
    tz = ZoneInfo(get_settings().timezone)
    for rule in s.execute(select(NotificationRule).where(NotificationRule.enabled.is_(True),
                                                         NotificationRule.mode == "digest")).scalars():
        cron = rule.digest_cron or "0 8 * * *"
        if rule.digest_next_at is None:
            rule.digest_next_at = croniter(cron, now.astimezone(tz)).get_next(datetime)
            continue
        if rule.digest_next_at > now:
            continue
        rule.digest_next_at = croniter(cron, now.astimezone(tz)).get_next(datetime)
        queued = s.execute(select(NotificationDelivery).where(
            NotificationDelivery.rule_id == rule.id, NotificationDelivery.status == "digest_queued")).scalars().all()
        by_channel: dict[Any, list[NotificationDelivery]] = {}
        for d in queued:
            by_channel.setdefault(d.channel_id, []).append(d)
        for cid, items in by_channel.items():
            for d in items:
                d.status, d.sent_at = "sent", now
                d.last_error = "included in digest"
            s.add(NotificationDelivery(
                rule_id=rule.id, channel_id=cid, channel_name=items[0].channel_name, event_type="digest",
                dedupe_key=f"digest:{rule.id}:{now.isoformat()}", subject=f"S.A.M. digest: {len(items)} notification(s) - {rule.name}",
                body={"count": len(items), "items": [d.subject for d in items][:50],
                      "url": get_settings().public_url + "/issues"}, status="pending", next_attempt_at=now, created_at=now))
            n += 1
    return n
