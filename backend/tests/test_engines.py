"""Engine unit/integration tests: HTTP guard, crypto, DST scheduling, notifications,
retention, audit integrity, correlation rules, scheduler."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, text, update

from app.core import audit
from app.core.db import session_scope, utcnow
from app.engines import correlation, notifications, reporting, retention
from app.integrations.base import (
    AuthenticationFailed,
    CategoryResult,
    DestinationNotAllowed,
    PermissionDenied,
    RateLimited,
)
from app.integrations.http import GuardedClient, check_destination
from app.models import (
    AssetMatchingDecision,
    AssetMatchingRule,
    AuditLog,
    CheckResult,
    CollectionRun,
    NotificationChannel,
    NotificationDelivery,
    NotificationRule,
    ReportSchedule,
    SourceRecord,
)
from tests.helpers import FakeConnector, collect, device


# ----------------------------------------------------------------------------- outbound HTTP guard
def _client(handler, **kw):
    return GuardedClient({"api.corp.example"}, transport=httpx.MockTransport(handler), skip_dns_check=True, **kw)


def test_http_guard_blocks_unlisted_hosts_plain_http_and_writes():
    c = _client(lambda r: httpx.Response(200, json={}), readonly_post_paths=(r"^/oauth/token$",))

    async def go():
        with pytest.raises(DestinationNotAllowed):
            await c.get("https://evil.example/x")
        with pytest.raises(DestinationNotAllowed):
            await c.get("http://api.corp.example/x")
        with pytest.raises(DestinationNotAllowed, match="read-only"):
            await c.post_query("https://api.corp.example/api/v1/jobs/1/start")
        assert (await c.post_query("https://api.corp.example/oauth/token")).status_code == 200
        assert not hasattr(c, "put") and not hasattr(c, "delete") and not hasattr(c, "patch")
    asyncio.run(go())


def test_ssrf_resolution_checks():
    for host in ("localhost", "169.254.169.254"):
        with pytest.raises(DestinationNotAllowed):
            check_destination(host, {host})


def test_http_retries_rate_limit_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}) if calls["n"] < 3 else httpx.Response(200, json={"ok": 1})
    c = _client(handler)
    assert asyncio.run(c.get_json("https://api.corp.example/x")) == {"ok": 1}
    assert c.request_count == 3 and c.retry_count == 2 and c.statuses == {"429": 2, "200": 1}

    async def nosleep(_):
        return None
    monkeypatch.setattr(asyncio, "sleep", nosleep)
    c2 = _client(lambda r: httpx.Response(429), max_retries=2)
    with pytest.raises(RateLimited):
        asyncio.run(c2.get("https://api.corp.example/x"))
    assert c2.request_count == 3  # bounded


def test_http_auth_errors_are_not_retried():
    for code, exc in ((401, AuthenticationFailed), (403, PermissionDenied)):
        c = _client(lambda r, code=code: httpx.Response(code))
        with pytest.raises(exc):
            asyncio.run(c.get("https://api.corp.example/x"))
        assert c.request_count == 1


def test_crypto_roundtrip_and_key_rotation(monkeypatch):
    from app.core import crypto
    from app.core.config import get_settings
    blob = crypto.encrypt_secrets({"password": "p@ss"})
    assert b"p@ss" not in blob and crypto.decrypt_secrets(blob) == {"password": "p@ss"}
    old = get_settings().credential_keys
    new = crypto.generate_key()
    monkeypatch.setattr(get_settings(), "credential_keys", f"{new},{old}")
    assert crypto.decrypt_secrets(blob) == {"password": "p@ss"}  # old ciphertext still readable
    rotated = crypto.reencrypt(blob)
    monkeypatch.setattr(get_settings(), "credential_keys", new)
    assert crypto.decrypt_secrets(rotated) == {"password": "p@ss"}
    with pytest.raises(crypto.CredentialError):
        crypto.decrypt_secrets(blob)


# ----------------------------------------------------------------------------- daylight saving time
def test_report_schedule_is_0900_local_across_dst():
    f = reporting.next_fire
    # winter (GMT): 09:00 London == 09:00 UTC
    assert f("0 9 * * *", "Europe/London", datetime(2026, 1, 15, 12, tzinfo=UTC)) == datetime(2026, 1, 16, 9, tzinfo=UTC)
    # clocks go forward 29 March 2026: 09:00 BST == 08:00 UTC
    assert f("0 9 * * *", "Europe/London", datetime(2026, 3, 28, 9, 0, 1, tzinfo=UTC)) == datetime(2026, 3, 29, 8, tzinfo=UTC)
    assert f("0 9 * * *", "Europe/London", datetime(2026, 3, 29, 8, 0, 1, tzinfo=UTC)) == datetime(2026, 3, 30, 8, tzinfo=UTC)
    # clocks go back 25 October 2026: 09:00 GMT == 09:00 UTC, exactly one report that day
    assert f("0 9 * * *", "Europe/London", datetime(2026, 10, 24, 8, 0, 1, tzinfo=UTC)) == datetime(2026, 10, 25, 9, tzinfo=UTC)
    assert f("0 9 * * *", "Europe/London", datetime(2026, 10, 25, 9, 0, 1, tzinfo=UTC)) == datetime(2026, 10, 26, 9, tzinfo=UTC)


def test_due_report_runs_once_and_reschedules(instance):
    now = utcnow()
    with session_scope() as s:
        sched = s.execute(select(ReportSchedule)).scalar_one()
        sched.next_run_at = now - timedelta(minutes=1)
    with session_scope() as s:
        assert reporting.run_due_reports(s, now) == 1
    with session_scope() as s:
        assert reporting.run_due_reports(s, now) == 0
        sched = s.execute(select(ReportSchedule)).scalar_one()
        assert sched.next_run_at > now and sched.next_run_at.astimezone(__import__("zoneinfo").ZoneInfo("Europe/London")).hour == 9


# ----------------------------------------------------------------------------- notifications
def _rule(s, **kw):
    ch = NotificationChannel(name="ops", type="email", config={"recipients": ["ops@example.test"]})
    s.add(ch)
    s.flush()
    r = NotificationRule(name="crit", event_types=["issue_new_critical", "collection_failed"], channel_ids=[str(ch.id)],
                         cooldown_minutes=240, **kw)
    s.add(r)
    s.flush()
    return ch, r


def _vol(free):
    from app.integrations.base import Record
    return CategoryResult(records=[Record(kind="volume", source_id="v1", name="test-vol", attributes={"free_pct": free})],
                          source_reported_count=1)


def test_no_repeat_notifications_for_unchanged_issue(instance):
    with session_scope() as s:
        _rule(s)
    FakeConnector.script["volumes"] = _vol(5.0)
    for _ in range(5):
        collect(instance, "volumes")
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(NotificationDelivery)).scalar_one() == 1


def test_delivery_retry_then_dead_and_success(instance):
    with session_scope() as s:
        _rule(s)
    FakeConnector.script["volumes"] = _vol(5.0)
    collect(instance, "volumes")
    sent = []

    def flaky(ch, subject, body):
        raise notifications.DeliveryError("smtp down")
    now = utcnow()
    with session_scope() as s:
        assert notifications.deliver_pending(s, now, flaky) == {"sent": 0, "failed": 1, "dead": 0}
    with session_scope() as s:
        d = s.execute(select(NotificationDelivery)).scalar_one()
        assert d.status == "failed" and d.next_attempt_at > now and "smtp down" in d.last_error
        assert notifications.deliver_pending(s, now, flaky)["failed"] == 0  # backoff respected
    with session_scope() as s:
        assert notifications.deliver_pending(s, now + timedelta(hours=1), lambda ch, sub, b: sent.append(sub))["sent"] == 1
    assert sent and "CRITICAL" in sent[0]


def test_maintenance_suppresses_notification_not_issue(instance):
    from app.models import Issue, MaintenanceWindow
    now = utcnow()
    with session_scope() as s:
        _rule(s)
        s.add(MaintenanceWindow(name="w", scope_type="all", starts_at=now - timedelta(minutes=1), ends_at=now + timedelta(hours=1)))
    FakeConnector.script["volumes"] = _vol(5.0)
    collect(instance, "volumes")
    with session_scope() as s:
        assert s.execute(select(NotificationDelivery.status)).scalar_one() == "suppressed_maintenance"
        i = s.execute(select(Issue)).scalar_one()
        assert i.severity == "critical" and i.technical_state == "open" and i.in_maintenance


def test_teams_webhook_host_allowlist_and_card():
    with pytest.raises(notifications.DeliveryError):
        notifications.send_teams("https://attacker.example/hook", "s", {})
    with pytest.raises(notifications.DeliveryError):
        notifications.send_teams("http://prod-1.westeurope.logic.azure.com/x", "s", {})
    seen = {}

    def handler(req):
        seen["body"] = req.content
        return httpx.Response(202)
    notifications.send_teams("https://prod-1.westeurope.logic.azure.com/workflows/abc", "Subject", {"a": 1, "url": "https://o/x"},
                             transport=httpx.MockTransport(handler))
    assert b"AdaptiveCard" in seen["body"] and b"Subject" in seen["body"]


# ----------------------------------------------------------------------------- audit / retention
def test_audit_chain_detects_tampering_and_db_blocks_modification():
    with session_scope() as s:
        for i in range(5):
            audit.record(s, audit.Actor(None, "tester"), "test.action", "thing", i, None, {"password": "hunter2", "n": i})
    with session_scope() as s:
        assert audit.verify_chain(s) == {"ok": True, "checked": 5, "broken_at_id": None}
        assert s.execute(select(AuditLog)).scalars().first().after["password"] == "***"
    for stmt in ("update audit_logs set action = 'x'", "delete from audit_logs", "truncate audit_logs"):
        with pytest.raises(Exception, match="append-only"), session_scope() as s:
            s.execute(text(stmt))
    with session_scope() as s:  # tamper with triggers disabled (DBA-level attack) -> chain verification catches it
        s.execute(text("alter table audit_logs disable trigger user"))
        s.execute(text("update audit_logs set object_id = 'tampered' where id = 3"))
        s.execute(text("alter table audit_logs enable trigger user"))
    with session_scope() as s:
        r = audit.verify_chain(s)
        assert r["ok"] is False and r["broken_at_id"] == 3


def test_retention_drops_old_partitions_and_rows(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(1)], source_reported_count=1)
    collect(instance)
    old = utcnow() - timedelta(days=1500)
    with session_scope() as s:
        retention.ensure_partitions(s, old)
        s.add(CheckResult(evaluated_at=old, check_id=__import__("uuid").uuid4(), check_version=1,
                          instance_id=instance, state="healthy"))
        s.add(CollectionRun(instance_id=instance, category="devices", status="success", started_at=old))
        audit.record(s, audit.SYSTEM, "old", "x")
        s.flush()
        s.execute(text("alter table audit_logs disable trigger user"))
        s.execute(text("update audit_logs set at = :o where action = 'old'"), {"o": old})
        s.execute(text("alter table audit_logs enable trigger user"))
    with session_scope() as s:
        out = retention.run_retention(s)
        assert out["check_results"] >= 1 and out["collection_runs"] == 1 and out["audit_logs"] == 1
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(CheckResult).where(CheckResult.evaluated_at < utcnow() - timedelta(days=1200))).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(CollectionRun)).scalar_one() == 1  # recent run kept
        assert retention.growth_estimate(s)["database_bytes"] > 0
    with session_scope() as s:
        audit.record(s, audit.SYSTEM, "recent", "x")
    with pytest.raises(Exception, match="append-only"), session_scope() as s:
        s.execute(text("delete from audit_logs"))  # retention flag does not leak outside its transaction


def test_unchanged_inventory_is_not_restored_every_cycle(instance):
    from app.models import SourceRecordChange
    recs = [device(i, last_contact_at="2026-01-01T00:00:00+00:00") for i in range(10)]
    FakeConnector.script["devices"] = CategoryResult(records=recs, source_reported_count=10)
    for _ in range(4):
        collect(instance)
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(SourceRecordChange)).scalar_one() == 10  # only 'created'
        assert s.execute(select(func.count()).select_from(SourceRecord)).scalar_one() == 10


# ----------------------------------------------------------------------------- correlation rules
def _two_instances(instance, name: str = "Fake B"):
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap
    from app.models import IntegrationInstance
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake", name=name, config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.flush()
        bootstrap.sync_schedules(s, b)
        return b.id


def test_weak_anchor_rules_are_rejected():
    with pytest.raises(ValueError, match="weak"):
        correlation.validate_rule([{"anchor": "ip_address", "required": True}])
    with pytest.raises(ValueError, match="required"):
        correlation.validate_rule([{"anchor": "hostname", "required": False}])


def test_hostname_only_rule_suggests_but_never_auto_links(instance):
    b = _two_instances(instance)
    with session_scope() as s:
        s.add(AssetMatchingRule(name="host", source_type="fake", target_type="fake", confidence=0.6, auto_link=False,
                                conditions=[{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True}]))
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "TEST-PC.corp.example", serial="A")], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(7, "test-pc", serial="B")], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        recs = s.execute(select(SourceRecord)).scalars().all()
        assert len({r.asset_id for r in recs}) == 2
        d = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalar_one()
        assert d.decision == "suggested" and d.reason["matched"][0]["value"] == "test-pc" and d.confidence < 0.85
        correlation.confirm_suggestion(s, d, audit.Actor(None, "eng"))
        s.flush()
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 1
        assert s.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "asset.confirm_match")).scalar_one() == 1


def test_non_unique_serial_is_ambiguous_and_placeholders_ignored(instance):
    b = _two_instances(instance)
    with session_scope() as s:
        s.add(AssetMatchingRule(name="serial", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, "a", serial="DUP-1"), device(2, "b", serial="dup 1"), device(3, "c", serial="To be filled by O.E.M."),
                 device(4, "d", serial="To be filled by O.E.M.")], source_reported_count=4)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(9, "z", serial="DUP1"), device(8, "y", serial="To be filled by O.E.M.")], source_reported_count=2)
    collect(b)
    with session_scope() as s:
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 6, "nothing merged"
        pend = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalars().all()
        assert [p.decision for p in pend] == ["ambiguous"] and len(pend[0].reason["candidates"]) == 2


def test_dry_run_previews_without_changing_anything(instance):
    b = _two_instances(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, serial="S1"), device(2, serial="S2")], source_reported_count=2)
    collect(instance)
    collect(b)
    rule = AssetMatchingRule(id=__import__("uuid").uuid4(), name="serial", source_type="fake", target_type="fake", confidence=0.95,
                             auto_link=True, enabled=True, version=0, priority=10, asset_types=[], filters=[],
                             conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}])
    with session_scope() as s:
        before = s.execute(select(func.count()).select_from(AssetMatchingDecision)).scalar_one()
        out = correlation.dry_run(s, [rule])
        assert out["records"] == 4 and out["would_link"] == 4 and out["examples"][0]["reason"]["matched"]
        assert s.execute(select(func.count()).select_from(AssetMatchingDecision)).scalar_one() == before
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 4


# ----------------------------------------------------------------------------- scheduler
def test_scheduler_dispatches_due_only_and_isolates_failures(instance):
    from app.models import CollectionSchedule, JobFailure
    from app.worker import scheduler
    queued = []
    now = utcnow()
    with session_scope() as s:
        for sc in s.execute(select(CollectionSchedule)).scalars():
            sc.next_run_at = now - timedelta(seconds=1) if sc.category == "devices" else now + timedelta(hours=1)
    out = scheduler.tick(now, lambda i, c, f: queued.append((i, c)))
    assert out["dispatched"] == 1 and queued == [(str(instance), "devices")]
    assert scheduler.tick(now + timedelta(seconds=30), lambda i, c, f: queued.append((i, c)))["dispatched"] == 0
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(JobFailure)).scalar_one() == 0


def test_one_integration_failing_does_not_affect_another(instance):
    b = _two_instances(instance)
    from app.integrations.base import ConnectionFailed
    FakeConnector.script["devices"] = lambda cursor, full: CategoryResult(records=[device(1)], source_reported_count=1)
    collect(b)
    FakeConnector.script["devices"] = ConnectionFailed("down")
    assert collect(instance).status == "failed"
    with session_scope() as s:
        ok = s.execute(select(CollectionRun).where(CollectionRun.instance_id == b)).scalar_one()
        assert ok.status == "success"
        sm = reporting.build_summary(s)
        rows = {r["name"]: r for r in sm["instances"]}
        assert rows["Fake B"]["assurance_status"] == "verified" and rows["Fake A"]["assurance_status"] == "failed"
        assert sm["assurance"]["status"] == "failed"


def test_apply_rules_links_existing_single_source_assets(instance):
    b = _two_instances(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, serial="S1"), device(2, serial="S2")], source_reported_count=2)
    collect(instance)
    collect(b)
    with session_scope() as s:
        s.add(AssetMatchingRule(name="serial", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
    with session_scope() as s:
        out = correlation.apply_rules(s, audit.Actor(None, "admin"))
        assert out["linked"] == 2
    with session_scope() as s:
        from app.models import Asset
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 2
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 2
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "merged")).scalar_one() == 2


def test_stale_data_is_flagged_and_notified(instance):
    from app.engines import assurance
    from app.models import AssuranceResult
    with session_scope() as s:
        ch = NotificationChannel(name="ops2", type="email", config={"recipients": ["ops@example.test"]})
        s.add(ch)
        s.flush()
        s.add(NotificationRule(name="stale", event_types=["data_stale"], channel_ids=[str(ch.id)]))
    FakeConnector.script["devices"] = CategoryResult(records=[device(1)], source_reported_count=1)
    collect(instance)
    later = utcnow() + timedelta(hours=3)
    with session_scope() as s:
        assert assurance.freshness_sweep(s, later) >= 1
        assert assurance.freshness_sweep(s, later + timedelta(minutes=5)) == 0  # not re-flagged every sweep
    with session_scope() as s:
        a = s.execute(select(AssuranceResult).where(AssuranceResult.is_latest.is_(True), AssuranceResult.category == "devices")).scalar_one()
        assert a.status == "stale"
        assert s.execute(select(func.count()).select_from(NotificationDelivery).where(NotificationDelivery.event_type == "data_stale")).scalar_one() == 1
        cats = set(s.execute(select(AssuranceResult.status).where(AssuranceResult.is_latest.is_(True), AssuranceResult.category != "devices")).scalars())
        assert cats == {"not_collected"}  # never-collected categories are not green either


def test_server_addresses_are_normalised_to_https():
    from app.integrations.base import get_connector_class
    veeam = get_connector_class("veeam_vbr").config_model
    for typed in ("PH-VE-10.domain.local", "ph-ve-10.domain.local/", "https://PH-VE-10.domain.local", " https://PH-VE-10.domain.local:9419/ "):
        assert veeam(base_url=typed, username="u").base_url.lower() == "https://ph-ve-10.domain.local:9419"
    assert veeam(base_url="vbr.corp.example:9420", username="u").base_url == "https://vbr.corp.example:9420"
    with pytest.raises(ValueError, match="https"):
        veeam(base_url="http://vbr.corp.example:9419", username="u")
    forti = get_connector_class("fortinet_fortigate").config_model
    assert forti(base_url="fw01.corp.example").base_url == "https://fw01.corp.example"  # no default port imposed
    vmware = get_connector_class("vmware_vcenter").config_model
    assert vmware(host="https://vc01.corp.example/ui", username="u").host == "vc01.corp.example"
    assert vmware(host="vc01.corp.example", username="u").host == "vc01.corp.example"


def test_new_built_in_rules_reach_existing_installs_without_resurrecting_deleted_ones():
    from app.models import SystemSetting
    with session_scope() as s:  # fixture already seeded: simulate an install from before a rule existed
        victim = s.execute(select(AssetMatchingRule).where(AssetMatchingRule.name.like("NinjaOne ↔ Entra%"))).scalar_one()
        s.delete(victim)
        row = s.get(SystemSetting, "correlation.seeded_rules")
        row.value = [n for n in row.value if not n.startswith("NinjaOne ↔ Entra")]
        edited = s.execute(select(AssetMatchingRule).where(AssetMatchingRule.name.like("Intune ↔ Entra%"))).scalar_one()
        edited.confidence = 0.5
    with session_scope() as s:
        assert correlation.seed_default_rules(s) == 1  # the missing new rule arrives
    with session_scope() as s:
        new = s.execute(select(AssetMatchingRule).where(AssetMatchingRule.name.like("NinjaOne ↔ Entra%"))).scalar_one()
        assert new.auto_link is False
        assert s.execute(select(AssetMatchingRule).where(AssetMatchingRule.name.like("Intune ↔ Entra%"))).scalar_one().confidence == 0.5
        s.delete(new)
    with session_scope() as s:
        assert correlation.seed_default_rules(s) == 0  # deliberately deleted: stays deleted


def test_chassis_type_comes_from_the_source_that_knows():
    from app.models import Asset
    def rec(itype, atype):
        return SourceRecord(integration_type=itype, asset_type=atype, name="ZT1", identifiers={}, attributes={},
                            last_seen_at=utcnow(), instance_id=None)
    a = Asset(asset_type="windows_laptop", display_name="")
    correlation._resolve_asset(a, [rec("microsoft_entra", "windows_laptop"), rec("ninjaone", "windows_desktop")], {}, None, utcnow())
    assert a.asset_type == "windows_desktop"
    correlation._resolve_asset(a, [rec("ninjaone", "physical_server"), rec("vmware_vcenter", "virtual_machine")], {}, None, utcnow())
    assert a.asset_type == "virtual_machine"


def _serial_rule(s):
    s.add(AssetMatchingRule(name="serial+host", source_type="fake", target_type="fake", confidence=0.95,
                            conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True},
                                        {"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": False}]))


def test_duplicate_serial_is_resolved_by_supporting_hostname(instance):
    """Two records in the other platform share a serial (e.g. a re-used or duplicated device entry);
    only one also has the same computer name -> that one is linked."""
    b = _two_instances(instance)
    with session_scope() as s:
        _serial_rule(s)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, "zt6045", serial="PW09AZ1C"), device(2, "old-name", serial="PW09AZ1C")], source_reported_count=2)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(9, "ZT6045", serial="PW09AZ1C")], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        by_id = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by_id["9"].asset_id == by_id["1"].asset_id != by_id["2"].asset_id
        d = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.decision == "auto_linked")).scalar_one()
        assert d.reason["tie_break"] == "chosen by supporting anchor"


def test_duplicate_serial_prefers_record_still_present_and_true_ties_stay_ambiguous(instance):
    b = _two_instances(instance)
    with session_scope() as s:
        _serial_rule(s)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, "pc-a", serial="DUP9"), device(2, "pc-a", serial="DUP9"), device(3, "pc-b", serial="TIE1"),
                 device(4, "pc-b", serial="TIE1")], source_reported_count=4)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(  # record 1 is removed from the source (stale duplicate cleaned up)
        records=[device(2, "pc-a", serial="DUP9"), device(3, "pc-b", serial="TIE1"), device(4, "pc-b", serial="TIE1")],
        source_reported_count=3)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(8, "pc-a", serial="DUP9"), device(9, "pc-b", serial="TIE1")], source_reported_count=2)
    collect(b)
    with session_scope() as s:
        by = {(str(r.instance_id), r.source_id): r for r in s.execute(select(SourceRecord)).scalars()}
        assert by[(str(b), "8")].asset_id == by[(str(instance), "2")].asset_id  # the live one, not the missing one
        tie = by[(str(b), "9")]
        assert tie.asset_id not in (by[(str(instance), "3")].asset_id, by[(str(instance), "4")].asset_id)
        pend = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalar_one()
        assert pend.decision == "ambiguous" and pend.source_record_id == tie.id


def test_matching_does_not_depend_on_collection_order_and_stale_suggestions_are_withdrawn(instance):
    """A suggestion raised while two candidates existed must not linger once one of them is gone,
    and assets that could not be linked when first collected are linked by the scheduled re-evaluation."""
    b = _two_instances(instance)
    with session_scope() as s:
        _serial_rule(s)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, "pc-x", serial="SER-X"), device(2, "pc-x", serial="SER-X")], source_reported_count=2)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(9, "pc-x", serial="SER-X")], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        assert s.execute(select(AssetMatchingDecision.decision).where(AssetMatchingDecision.status == "pending")).scalar_one() == "ambiguous"
    # the duplicate is cleaned up in the source system
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, "pc-x", serial="SER-X")], source_reported_count=1)
    collect(instance)
    with session_scope() as s:
        out = correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False)
        assert out["linked"] == 1 and out["withdrawn"] == 1
    with session_scope() as s:
        by = {(str(r.instance_id), r.source_id): r for r in s.execute(select(SourceRecord)).scalars()}
        assert by[(str(b), "9")].asset_id == by[(str(instance), "2")].asset_id
        assert s.execute(select(func.count()).select_from(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalar_one() == 0
        assert correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False) == {"linked": 0, "suggested": 0, "ambiguous": 0, "withdrawn": 0, "merged": 0}
        assert s.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "correlation.apply_rules")).scalar_one() == 1


def test_bulk_confirm_skips_ambiguous_and_is_audited(client, instance):
    from tests.helpers import login
    b = _two_instances(instance)
    with session_scope() as s:
        s.add(AssetMatchingRule(name="host", source_type="fake", target_type="fake", confidence=0.6, auto_link=False,
                                conditions=[{"anchor": "hostname", "transforms": ["lower"], "required": True}]))
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, "h1", serial="A1"), device(2, "h2", serial="A2"), device(3, "dup", serial="A3"), device(4, "dup", serial="A4")],
        source_reported_count=4)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(7, "h1", serial="B1"), device(8, "h2", serial="B2"), device(9, "dup", serial="B3")], source_reported_count=3)
    collect(b)
    login(client, "engineer")
    items = client.get("/api/correlation/decisions?status=pending&page_size=50").json()["items"]
    assert sorted(i["decision"] for i in items) == ["ambiguous", "suggested", "suggested"]
    assert client.get("/api/correlation/decisions?status=pending&rule=host").json()["total"] == 3
    r = client.post("/api/correlation/decisions/bulk", json={"ids": [i["id"] for i in items], "action": "confirm"}).json()
    assert r["done"] == 2 and len(r["skipped"]) == 1 and "ambiguous" in r["skipped"][0]["reason"]
    with session_scope() as s:
        assert len({x.asset_id for x in s.execute(select(SourceRecord)).scalars()}) == 5  # 7 records, two pairs merged
        assert s.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "asset.confirm_match")).scalar_one() == 2
    login(client, "viewer")
    assert client.post("/api/correlation/decisions/bulk", json={"ids": [1], "action": "reject"}).status_code == 403


def test_coverage_is_unknown_not_missing_when_an_unmatched_record_has_the_same_name(instance):
    """A device whose protection record exists but has not been matched yet must not be reported
    as unprotected; one with no such record anywhere must be."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, CheckState, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="Protection", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_protection", name="Devices without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["physical_server"], "required_type": "fake2", "severity": "warning"},
                              warning=None, critical=None, freshness_minutes=120))
        s.add(AssetMatchingRule(name="serial x", source_type="fake", target_type="fake2", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    FakeConnector.script = {"devices": CategoryResult(
        records=[device(1, "pc-linked", serial="S1"), device(2, "PC-NameOnly.corp.example", serial="S2"), device(3, "pc-bare", serial="S3")],
        source_reported_count=3), "alerts": CategoryResult(source_reported_count=0), "volumes": CategoryResult(source_reported_count=0)}
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(  # protection platform: one matches by serial, one only shares the name
        records=[device(11, "pc-linked", serial="S1"), device(12, "pc-nameonly", serial="OTHER")], source_reported_count=2)
    collect(b_id)
    with session_scope() as s:
        coverage.evaluate_coverage(s)
    with session_scope() as s:
        st, = [x for x in s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                                    .where(CheckDefinition.key == "coverage.test_protection")).scalars()]
        assert (st.assessed_count, st.affected_count, st.unknown_count) == (3, 1, 1)
        assert st.state == "warning" and st.evidence["possible_unconfirmed_matches"] == 1
        issues_ = s.execute(select(Issue).where(Issue.technical_state == "open")).scalars().all()
        assert [i.title for i in issues_] == ["Devices without protection: pc-bare"]
    # engineer confirms the name-only pair (here: a manual link) -> covered
    with session_scope() as s:
        rec = s.execute(select(SourceRecord).where(SourceRecord.source_id == "12")).scalar_one()
        target = s.execute(select(SourceRecord).where(SourceRecord.source_id == "2")).scalar_one()
        from app.models import Asset
        correlation.manual_link(s, rec, s.get(Asset, target.asset_id), audit.Actor(None, "eng"))
    with session_scope() as s:
        coverage.evaluate_coverage(s)
        st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                       .where(CheckDefinition.key == "coverage.test_protection")).scalar_one()
        assert (st.affected_count, st.unknown_count) == (1, 0)


def test_a_rebuilt_machine_is_not_reported_unprotected_while_its_agent_sits_with_its_old_entry(instance):
    """Seen live: a laptop is rebuilt under a new name and its old entry stays behind on the management
    platform. The protection platform is collected first, so its record joins the old entry's asset by
    serial number; the new entry then gets an asset of its own (one record per platform per asset) and
    was reported as having no agent - for good. It is the same hardware and the agent is on it."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, CheckState, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="Protection", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_rebuilt", name="Devices without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["windows_laptop"], "required_type": "fake2", "severity": "warning",
                                    "title": "{name} has no protection agent"},
                              applicability=[{"field": "last_contact_at", "op": "within_days", "value": 90}],
                              warning=None, critical=None, freshness_minutes=120))
        s.add(AssetMatchingRule(name="protection x management by serial", source_type="fake2", target_type="fake", confidence=0.93,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True},
                                            {"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": False}]))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    empty = CategoryResult(source_reported_count=0)
    lap, tag = {"asset_type": "windows_laptop"}, "5CG-1234XYZ"
    FakeConnector.script = {"alerts": empty, "volumes": empty,
                            "devices": CategoryResult(records=[device(1, "pc1000", serial=tag, **lap)], source_reported_count=1)}
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(11, "pc1000", serial=tag, **lap)], source_reported_count=1)
    collect(b_id)
    # rebuilt as zt2000. Protection platform first: its new record, and an unrelated machine whose
    # serial number was never filled in by the manufacturer
    FakeConnector.script["devices"] = CategoryResult(records=[
        device(12, "zt2000", serial="5cg1234xyz", **lap), device(14, "kiosk-a", serial="Default string", **lap)], source_reported_count=2)
    collect(b_id)
    FakeConnector.script["devices"] = CategoryResult(records=[
        device(1, "pc1000", serial=tag, last_contact_at=(utcnow() - timedelta(days=20)).isoformat(), **lap),  # the entry left behind
        device(2, "zt2000", serial=tag, **lap),                      # the same hardware under its new name
        device(3, "pc-bare", serial="5CG9999AAA", **lap),            # no agent anywhere: a real gap
        device(4, "kiosk-b", serial="Default string", **lap),        # shares only a stock serial with kiosk-a: a real gap
    ], source_reported_count=4)
    collect(instance)
    with session_scope() as s:
        coverage.evaluate_coverage(s)
    with session_scope() as s:
        by_name = {(r.integration_type, r.name): r for r in s.execute(select(SourceRecord).where(
            SourceRecord.kind == "device", SourceRecord.missing_since.is_(None))).scalars()}
        # the situation under test: the agent's record is on the old entry's asset, not on the new entry's
        assert by_name["fake2", "zt2000"].asset_id == by_name["fake", "pc1000"].asset_id != by_name["fake", "zt2000"].asset_id
        st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                       .where(CheckDefinition.key == "coverage.test_rebuilt")).scalar_one()
        open_ = sorted(i.title for i in s.execute(select(Issue).where(
            Issue.technical_state == "open", Issue.check_id == st.check_id)).scalars())
        assert open_ == ["kiosk-b has no protection agent", "pc-bare has no protection agent"]
        assert (st.state, st.assessed_count, st.affected_count, st.unknown_count) == ("warning", 4, 2, 0)
        # counted as covered, and said so: which entry, and the record that covers it
        assert st.evidence["covered_on_another_entry"] == {"count": 1, "samples": [
            {"record_id": by_name["fake", "zt2000"].id, "name": "zt2000", "covered_by": "zt2000"}]}


def test_the_same_serial_number_under_another_name_is_not_known_and_never_counts_as_covered(instance):
    """Seen live: a server is moved to another hypervisor and renamed. Its old entry stays on the
    management platform with the agent's record linked to it, and the agent now reports the new
    machine's serial number under the old name. The new entry may be that machine - or a copy of it
    with no agent. A serial number alone must not make it healthy, and it is not a plain gap either."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import Asset, CheckDefinition, CheckState, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="Protection", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_renamed", name="Servers without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["physical_server"], "required_type": "fake2", "severity": "warning",
                                    "title": "{name} has no protection agent"},
                              warning=None, critical=None, freshness_minutes=120))
        s.add(AssetMatchingRule(name="protection x management by serial", source_type="fake2", target_type="fake", confidence=0.93,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    empty = CategoryResult(source_reported_count=0)
    old_hw, new_hw = "VM-AAAA-1111", "HV-BBBB-2222"

    def state():
        with session_scope() as s:
            coverage.evaluate_coverage(s)
        with session_scope() as s:
            st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                           .where(CheckDefinition.key == "coverage.test_renamed")).scalar_one()
            issue = s.execute(select(Issue).where(Issue.check_id == st.check_id,
                                                  Issue.title == "bg-app-01 has no protection agent")).scalar_one_or_none()
            return (st.state, st.affected_count, st.unknown_count), st.evidence, issue and (issue.technical_state, issue.unknown_reason)

    FakeConnector.script = {"alerts": empty, "volumes": empty,
                            "devices": CategoryResult(records=[device(1, "hq-app-01", serial=old_hw)], source_reported_count=1)}
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(21, "hq-app-01", serial=old_hw)], source_reported_count=1)
    collect(b_id)
    assert state()[0] == ("healthy", 0, 0)
    # the new entry appears; nothing on the protection platform points at it yet: a plain gap
    FakeConnector.script["devices"] = CategoryResult(records=[
        device(1, "hq-app-01", serial=old_hw, last_contact_at=(utcnow() - timedelta(days=3)).isoformat()),
        device(2, "bg-app-01", serial=new_hw)], source_reported_count=2)
    collect(instance)
    counts, _, issue = state()
    assert counts == ("warning", 1, 0) and issue == ("open", None)
    # the agent now reports the new machine's serial number, still under the old name
    FakeConnector.script["devices"] = CategoryResult(records=[device(21, "hq-app-01", serial=new_hw)], source_reported_count=1)
    collect(b_id)
    counts, evidence, issue = state()
    assert counts == ("unknown", 0, 1)  # not a gap that can be asserted - and not healthy
    assert evidence["same_serial_other_name"]["samples"][0]["name"] == "bg-app-01"
    assert evidence["same_serial_other_name"]["samples"][0]["listed_as"] == "hq-app-01"
    assert "covered_on_another_entry" not in evidence
    assert issue[0] == "unknown" and "same serial number exists under another name (hq-app-01)" in issue[1]
    # an engineer confirms it is this machine: the record is linked to it, and only then is it covered
    with session_scope() as s:
        rec = s.execute(select(SourceRecord).where(SourceRecord.source_id == "21")).scalar_one()
        target = s.execute(select(SourceRecord).where(SourceRecord.source_id == "2")).scalar_one()
        correlation.manual_link(s, rec, s.get(Asset, target.asset_id), audit.Actor(None, "eng"))
    counts, _, issue = state()
    assert counts[2] == 0 and issue[0] == "resolved"
    assert counts[1] == 1  # what is left is the old entry, which now has nothing behind it


def test_devices_silent_for_90_days_are_left_out_of_the_protection_check(instance):
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, CheckState, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="Protection", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_stale", name="Devices without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["physical_server"], "required_type": "fake2", "severity": "warning"},
                              applicability=[{"field": "last_contact_at", "op": "within_days", "value": 90}],
                              warning=None, critical=None, freshness_minutes=120))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    recent, old = utcnow().isoformat(), (utcnow() - timedelta(days=120)).isoformat()
    empty = CategoryResult(source_reported_count=0)

    def run(contact_for_2):
        FakeConnector.script = {"alerts": empty, "volumes": empty, "devices": CategoryResult(
            records=[device(1, "pc-active", last_contact_at=recent), device(2, "pc-gone", last_contact_at=contact_for_2),
                     device(3, "pc-no-timestamp", last_contact_at=None)], source_reported_count=3)}
        collect(instance)
        FakeConnector.script["devices"] = empty
        collect(b_id)
        with session_scope() as s:
            coverage.evaluate_coverage(s)
            st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                           .where(CheckDefinition.key == "coverage.test_stale")).scalar_one()
            open_ = sorted(i.title.split(": ")[1] for i in s.execute(select(Issue).where(
                Issue.technical_state == "open", Issue.check_id == st.check_id)).scalars())
            return st.assessed_count, st.affected_count, open_

    assert run(recent) == (3, 3, ["pc-active", "pc-gone", "pc-no-timestamp"])
    # the device goes quiet for 120 days: it drops out of the check and its issue closes; a device
    # with no timestamp at all is still checked (never assumed stale)
    assert run(old) == (2, 2, ["pc-active", "pc-no-timestamp"])
    with session_scope() as s:
        gone = s.execute(select(Issue).where(Issue.title == "Devices without protection: pc-gone")).scalar_one()
        assert gone.technical_state == "resolved" and gone.resolution_method == "no_longer_applicable"
    assert run(recent)[1] == 3  # it comes back online without protection: flagged again
    with session_scope() as s:
        assert s.execute(select(Issue).where(Issue.title == "Devices without protection: pc-gone")).scalar_one().recurrence_count == 1


def test_built_in_check_improvements_reach_existing_installs_and_respect_edits():
    """Replays this check's real history: shipped for all NinjaOne computers, later given the 90-day
    condition, later split into workstation and server checks."""
    from app.engines import checks
    from app.models import CheckDefinition, CheckPolicyVersion, Exclusion, SystemSetting
    key, server_key = "coverage.ninjaone_endpoint_protection", "coverage.ninjaone_server_protection"
    ws = {"field": "node_class", "op": "in", "value": ["WINDOWS_WORKSTATION", "MAC"]}

    def rewind(applicability, version, revision):
        """Put the database back to how an older release left it, version history included: shipped, then
        the 90-day update by the system, then (version 3) the administrator's own change."""
        with session_scope() as s:
            c = s.execute(select(CheckDefinition).where(CheckDefinition.key == key)).scalar_one()
            c.applicability, c.version, c.name = applicability, version, "NinjaOne devices missing from Trend Vision One"
            s.execute(text("alter table check_policy_versions disable trigger user"))  # test-only rewind of history
            s.execute(text("delete from check_definitions where key = :k"), {"k": server_key})
            s.execute(text("delete from check_policy_versions where check_id = :c"), {"c": c.id})
            s.execute(text("alter table check_policy_versions enable trigger user"))
            ninety = [{"field": "last_contact_at", "op": "within_days", "value": 90}]
            for n, who, was in ((1, "system", []), (2, "system (built-in definition update)", ninety), (3, "Sam Admin", applicability))[:version]:
                s.add(CheckPolicyVersion(check_id=c.id, version=n, actor=who, snapshot={"spec": c.spec, "applicability": was}))
            for k, v in (("checks.builtin_revisions", revision), ("checks.builtin_versions", None)):
                row = s.get(SystemSetting, k)
                val = {x: y for x, y in (row.value or {}).items() if x not in (key, server_key)}
                if v is not None:
                    val[key] = v
                row.value = val

    def state():
        with session_scope() as s:
            c = s.execute(select(CheckDefinition).where(CheckDefinition.key == key)).scalar_one()
            srv = s.execute(select(CheckDefinition).where(CheckDefinition.key == server_key)).scalar_one()
            return c, srv

    # 1) an install on the 90-day release, never edited by an administrator (version 2 came from the system)
    rewind([{"field": "last_contact_at", "op": "within_days", "value": 90}], version=2, revision=2)
    with session_scope() as s:
        s.add(Exclusion(kind="other", name_pattern="kiosk-*", check_keys=[key], reason="kiosk image", owner_name="Ops"))
    with session_scope() as s:
        assert checks.seed_default_checks(s) == 2  # workstation check updated + server check added
        assert checks.seed_default_checks(s) == 0  # once only
    c, srv = state()
    assert c.name.startswith("NinjaOne workstations") and ws in c.applicability and len(c.applicability) == 2
    assert "other" in c.spec["population_asset_types"]  # Macs
    assert srv.applicability[1]["value"] == ["WINDOWS_SERVER", "LINUX_SERVER"] and srv.enabled
    with session_scope() as s:  # an exemption naming the old combined check now covers both halves
        assert s.execute(select(Exclusion.check_keys)).scalar_one() == [key, server_key]

    # 2) an install where the administrator changed the period to 30 days: their value is kept, and the
    #    workstation condition is still added so the two checks can never overlap
    rewind([{"field": "last_contact_at", "op": "within_days", "value": 30}], version=3, revision=2)
    with session_scope() as s:
        checks.seed_default_checks(s)
    c, _ = state()
    assert {"field": "last_contact_at", "op": "within_days", "value": 30} in c.applicability and ws in c.applicability


def test_re_registered_device_matches_the_twin_that_is_still_reporting(instance):
    """A device re-registered in the RMM leaves a dormant twin with the same name and serial.
    Other platforms' records must attach to the one still in contact, automatically."""
    b = _two_instances(instance)
    with session_scope() as s:
        _serial_rule(s)
    long_ago = (utcnow() - timedelta(days=340)).isoformat()
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(443, "zt4876", serial="NXV1", last_contact_at=long_ago), device(2163, "zt4876", serial="NXV1")],
        source_reported_count=2)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(9, "ZT4876", serial="NXV1")], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["9"].asset_id == by["2163"].asset_id != by["443"].asset_id
        d = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.decision == "auto_linked")).scalar_one()
        assert "no contact for 90+ days" in d.reason["tie_break"]
        assert s.execute(select(func.count()).select_from(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalar_one() == 0


def test_asset_leaves_active_inventory_when_no_source_reports_it_and_returns_if_one_does(instance, client):
    from app.models import Asset
    from tests.helpers import login
    two = CategoryResult(records=[device(443, "zt4876"), device(2163, "zt4876")], source_reported_count=2)
    FakeConnector.script["devices"] = two
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(2163, "zt4876")], source_reported_count=1)  # 443 merged away at source
    collect(instance)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert s.get(Asset, by["443"].asset_id).status == "absent" and s.get(Asset, by["2163"].asset_id).status == "active"
        assert s.execute(select(func.count()).select_from(Asset)).scalar_one() == 2  # kept, not deleted
    login(client, "engineer")
    assert client.get("/api/assets?q=zt4876").json()["total"] == 1  # default view: active only
    assert client.get("/api/assets?q=zt4876&status=absent").json()["total"] == 1
    assert client.get("/api/dashboard/summary").json()["assets"]["total"] == 1
    FakeConnector.script["devices"] = two  # it reappears
    collect(instance)
    assert client.get("/api/assets?q=zt4876").json()["total"] == 2


def test_re_registered_device_takes_over_from_its_removed_predecessor(instance):
    """Seen live: the RMM re-registers a laptop as a new device; Intune/Entra/Trend stay linked to
    the old entry. When the old entry is removed at the source, the new one must join that asset
    automatically instead of leaving two assets for one laptop."""
    from app.models import Asset
    b = _two_instances(instance)
    with session_scope() as s:
        _serial_rule(s)
    FakeConnector.script["devices"] = CategoryResult(records=[device(443, "zt4876", serial="NXV1")], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(9, "ZT4876", serial="NXV1")], source_reported_count=1)
    collect(b)  # other platform links to the original entry
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(443, "zt4876", serial="NXV1"), device(2163, "zt4876", serial="NXV1")], source_reported_count=2)
    collect(instance)  # re-registered: both entries exist for a while
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["443"].asset_id == by["9"].asset_id != by["2163"].asset_id
    FakeConnector.script["devices"] = CategoryResult(records=[device(2163, "zt4876", serial="NXV1")], source_reported_count=1)
    collect(instance)  # old entry merged/deleted at the source
    with session_scope() as s:
        correlation.sync_asset_presence(s)
        correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False)  # already adopted straight after the collection
        correlation.sync_asset_presence(s)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["2163"].asset_id == by["9"].asset_id  # the live records are one asset again
        assert by["443"].missing_since is not None and by["443"].asset_id is not None  # old record kept as history
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 1


def test_replacement_joins_the_asset_that_holds_the_other_platforms(instance):
    """As above but with two other platforms' records on the old asset (the live case: Entra,
    Intune and Trend). The lone replacement record moves to them, not the other way round."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap
    from app.models import Asset, IntegrationInstance
    b = _two_instances(instance)
    with session_scope() as s:
        _serial_rule(s)
        c = IntegrationInstance(type_key="fake", name="Fake C", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(c)
        s.flush()
        bootstrap.sync_schedules(s, c)
        c_id = c.id
    one = lambda sid: CategoryResult(records=[device(sid, "zt4876", serial="NXV1")], source_reported_count=1)  # noqa: E731
    FakeConnector.script["devices"] = one(443)
    collect(instance)
    FakeConnector.script["devices"] = one(9)
    collect(b)
    FakeConnector.script["devices"] = one(10)
    collect(c_id)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(443, "zt4876", serial="NXV1"), device(2163, "zt4876", serial="NXV1")], source_reported_count=2)
    collect(instance)
    FakeConnector.script["devices"] = one(2163)
    collect(instance)
    with session_scope() as s:
        correlation.sync_asset_presence(s)
        correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["2163"].asset_id == by["9"].asset_id == by["10"].asset_id == by["443"].asset_id
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 1


def test_same_named_replacement_adopts_the_removed_records_asset_without_any_rule(instance):
    """Straight after collection, with no matching rule involved: the old entry vanishes, a new
    entry with the same name appears, and it takes over the asset the other platforms are on."""
    from app.models import Asset
    b = _two_instances(instance)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(443, "ZT4876", serial="NXV1", asset_type="windows_laptop"), device(500, "ZT9000", serial="OLD-HW", asset_type="windows_laptop"), device(600, "SRV01", serial="SRV-HW")], source_reported_count=2)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(9, "other-name-9", serial="X9", asset_type="windows_laptop"), device(10, "other-name-10", serial="X10", asset_type="windows_laptop"),
                 device(11, "other-name-11", serial="X11")], source_reported_count=3)
    collect(b)
    with session_scope() as s:  # an engineer linked the other platform's records to them
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        correlation.manual_link(s, by["9"], s.get(Asset, by["443"].asset_id), audit.Actor(None, "eng"))
        correlation.manual_link(s, by["10"], s.get(Asset, by["500"].asset_id), audit.Actor(None, "eng"))
        correlation.manual_link(s, by["11"], s.get(Asset, by["600"].asset_id), audit.Actor(None, "eng"))
    FakeConnector.script["devices"] = CategoryResult(  # both re-registered; ZT9000 is now different hardware
        records=[device(2163, "zt4876", serial="NXV1", asset_type="windows_laptop"),
                 device(501, "ZT9000", serial="NEW-HW", asset_type="windows_laptop"), device(601, "SRV01", serial="SRV-HW")],
        source_reported_count=3)
    collect(instance)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["2163"].asset_id == by["9"].asset_id == by["443"].asset_id  # adopted, old record kept as history
        assert by["501"].asset_id != by["10"].asset_id  # same name, different serial: not adopted
        assert by["601"].asset_id != by["11"].asset_id  # servers are never taken over by name
        d = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.source_record_id == by["2163"].id,
                                                          AssetMatchingDecision.decision == "auto_linked")).scalar_one()
        assert d.reason["rule"].startswith("Successor") and d.reason["replaces_record_id"] == by["443"].id
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 5


def test_issues_on_a_removed_duplicate_are_closed_not_left_unknown(instance):
    """A stale twin is dropped from the source: its coverage issue no longer applies, and its
    ordinary issue is closed because the newer entry is checked in its place. A device that
    simply vanishes with no replacement still goes to unknown (no evidence it was fixed)."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="Protection", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_gone", name="Devices without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["windows_laptop"], "required_type": "fake2", "severity": "warning"},
                              warning=None, critical=None, freshness_minutes=120))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    old = (utcnow() - timedelta(hours=5)).isoformat()  # also trips the ordinary "device offline" check
    empty = CategoryResult(source_reported_count=0)
    FakeConnector.script = {"alerts": empty, "volumes": empty, "devices": CategoryResult(records=[
        device(443, "ZT4876", asset_type="windows_laptop", last_contact_at=old),
        device(2163, "zt4876", asset_type="windows_laptop"), device(7, "LONER", asset_type="windows_laptop", last_contact_at=old)],
        source_reported_count=3)}
    collect(instance)
    FakeConnector.script["devices"] = empty
    collect(b_id)
    with session_scope() as s:
        coverage.evaluate_coverage(s)
        assert s.execute(select(func.count()).select_from(Issue).where(Issue.technical_state == "open")).scalar_one() == 5
    FakeConnector.script["devices"] = CategoryResult(records=[device(2163, "zt4876", asset_type="windows_laptop")], source_reported_count=1)
    collect(instance)  # the stale twin and LONER are gone from the source
    with session_scope() as s:
        coverage.evaluate_coverage(s)
    with session_scope() as s:
        state = {(i.title, i.technical_state, i.resolution_method) for i in s.execute(select(Issue)).scalars()}
        assert state == {
            ("Devices without protection: ZT4876", "resolved", "no_longer_applicable"),
            ("Devices without protection: LONER", "resolved", "no_longer_applicable"),
            ("Devices without protection: zt4876", "open", None),          # the live entry really has no protection
            ("Device offline: ZT4876", "resolved", "no_longer_applicable"),  # replaced by the newer entry
            ("Device offline: LONER", "unknown", None),                      # vanished, nothing replaces it
        }


def test_trend_without_ninjaone_check_ships_and_is_not_swept_up_by_protection_exemptions():
    from app.engines.checks import KIND_CHECK_HINTS
    from app.models import CheckDefinition
    with session_scope() as s:
        c = s.execute(select(CheckDefinition).where(CheckDefinition.key == "coverage.security_agent_rmm")).scalar_one()
        assert c.integration_type == "trend_vision_one" and c.spec["required_type"] == "ninjaone" and c.enabled
        assert c.applicability == [{"field": "last_connected_at", "op": "within_days", "value": 90}]
    # a "no endpoint protection required" exemption must not silence "has protection but no RMM agent"
    assert not any(h in "coverage.security_agent_rmm" for h in KIND_CHECK_HINTS["no_endpoint_protection_required"])


def test_narrowing_a_coverage_check_closes_issues_for_devices_now_out_of_scope(instance):
    """When the combined check becomes workstation-only, the server's old issue closes as out of
    scope and the new server check raises its own; an exempted device stays exempt in both."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, Exclusion, IntegrationInstance, Issue
    spec = {"population_asset_types": ["physical_server", "windows_laptop"], "required_type": "fake2", "severity": "warning"}
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="Protection", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_protection_all", name="Devices without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage", spec=spec, warning=None, critical=None,
                              freshness_minutes=120))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    empty = CategoryResult(source_reported_count=0)
    FakeConnector.script = {"alerts": empty, "volumes": empty, "devices": CategoryResult(records=[
        device(1, "LAPTOP-1", asset_type="windows_laptop", node_class="WINDOWS_WORKSTATION"),
        device(2, "SERVER-1", node_class="WINDOWS_SERVER"), device(3, "SERVER-EXEMPT", node_class="LINUX_SERVER")],
        source_reported_count=3)}
    collect(instance)
    FakeConnector.script["devices"] = empty
    collect(b_id)
    with session_scope() as s:
        rec = s.execute(select(SourceRecord).where(SourceRecord.name == "SERVER-EXEMPT")).scalar_one()
        s.add(Exclusion(kind="no_endpoint_protection_required", asset_id=rec.asset_id, reason="appliance", owner_name="Ops"))
    with session_scope() as s:
        coverage.evaluate_coverage(s)
        assert sorted(i.title.split(": ")[1] for i in s.execute(select(Issue).where(Issue.technical_state == "open")).scalars()) \
            == ["LAPTOP-1", "SERVER-1"]
    with session_scope() as s:  # the split
        c = s.execute(select(CheckDefinition).where(CheckDefinition.key == "coverage.test_protection_all")).scalar_one()
        c.applicability = [{"field": "node_class", "op": "in", "value": ["WINDOWS_WORKSTATION"]}]
        c.spec = {**spec, "population_asset_types": ["windows_laptop"]}
        s.add(CheckDefinition(key="coverage.test_protection_servers", name="Servers without protection", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage", spec=spec, warning=None, critical=None,
                              applicability=[{"field": "node_class", "op": "in", "value": ["WINDOWS_SERVER", "LINUX_SERVER"]}],
                              freshness_minutes=120))
    with session_scope() as s:
        coverage.evaluate_coverage(s)
    with session_scope() as s:
        got = {(i.title, i.technical_state, i.resolution_note) for i in s.execute(select(Issue)).scalars()}
        assert got == {
            ("Devices without protection: LAPTOP-1", "open", None),
            ("Devices without protection: SERVER-1", "resolved", "The device is no longer in the scope of this check"),
            ("Servers without protection: SERVER-1", "open", None),
        }  # SERVER-EXEMPT never appears under either check


# ----------------------------------------------------------------------------- name-identified (VDI) devices
def _vdi(prefixes=("vdi-",), **extra):
    from app.models import SystemSetting
    with session_scope() as s:
        row = s.get(SystemSetting, "vdi")
        val = {"name_prefixes": list(prefixes), **extra}
        if row is None:
            s.add(SystemSetting(key="vdi", value=val))
        else:
            row.value = val


def _asset_counts():
    from app.models import Asset
    with session_scope() as s:
        return dict(s.execute(select(Asset.status, func.count()).group_by(Asset.status)).all())


def test_reprovisioned_vdi_desktop_stays_one_asset(instance):
    from app.models import Asset
    _vdi()
    vm = lambda sid, name: device(sid, name, asset_type="virtual_machine", serial=f"VMW-{sid}")  # noqa: E731
    FakeConnector.script["devices"] = CategoryResult(records=[vm(1, "VDI-001"), vm(50, "APP-SRV")], source_reported_count=2)
    collect(instance)
    for new_id in (2, 3, 4):  # re-provisioned three times: every identifier changes, the name does not
        FakeConnector.script["devices"] = CategoryResult(records=[vm(new_id, "VDI-001"), vm(50, "APP-SRV")], source_reported_count=2)
        collect(instance)
    assert _asset_counts() == {"active": 2}  # no new asset, no leftovers of any status
    with session_scope() as s:
        recs = s.execute(select(SourceRecord).where(func.lower(SourceRecord.name) == "vdi-001")).scalars().all()
        assert len({r.asset_id for r in recs}) == 1 and sum(r.missing_since is None for r in recs) == 1
        a = s.get(Asset, recs[0].asset_id)
        assert a.group_labels == ["VDI"] and a.display_name.lower() == "vdi-001"
        srv = s.execute(select(SourceRecord).where(SourceRecord.name == "APP-SRV")).scalar_one()
        assert s.get(Asset, srv.asset_id).group_labels == []  # other machines are untouched


def test_stale_vdi_twin_in_a_source_is_superseded_by_the_latest_and_other_sources_share_the_asset(instance):
    b = _two_instances(instance)
    _vdi()
    old = (utcnow() - timedelta(days=20)).isoformat()
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "VDI-007", asset_type="virtual_machine")], source_reported_count=1)
    collect(instance)
    # the second platform still lists the previous incarnation next to the current one
    FakeConnector.script["devices"] = CategoryResult(records=[
        device(70, "vdi-007.corp.example", asset_type="virtual_machine", last_contact_at=old),
        device(71, "vdi-007.corp.example", asset_type="virtual_machine"),
        device(80, "LAPTOP-X", asset_type="windows_laptop", last_contact_at=old), device(81, "LAPTOP-X", asset_type="windows_laptop")],
        source_reported_count=4)
    out = collect(b)
    assert _asset_counts() == {"active": 3}  # VDI-007 (one asset, two platforms) + the two LAPTOP-X records, untouched
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert "70" not in by and by["71"].asset_id == by["1"].asset_id  # no rule needed: the name is the identity
        run = s.get(CollectionRun, out.run_id)
        assert (run.received_count, run.unique_count, run.duplicate_count) == (4, 3, 1)
        from app.models import CollectionError
        e = s.execute(select(CollectionError).where(CollectionError.run_id == out.run_id, CollectionError.error_class == "superseded_by_name")).scalar_one()
        assert "superseded by 71" in e.message


def test_existing_vdi_duplicates_are_folded_together_when_prefixes_are_configured_and_old_incarnations_purged(instance):
    from app.models import Asset, Issue
    b = _two_instances(instance)
    old = (utcnow() - timedelta(hours=5)).isoformat()
    for inst, sid in ((instance, 1), (b, 9)):
        FakeConnector.script["devices"] = CategoryResult(
            records=[device(sid, "VDI-042", asset_type="virtual_machine", last_contact_at=old)], source_reported_count=1)
        collect(inst)
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, "VDI-042", asset_type="virtual_machine")], source_reported_count=1)
    collect(instance)  # re-provisioned before anyone configured prefixes: a third asset
    assert _asset_counts() == {"active": 2, "absent": 1} or sum(_asset_counts().values()) == 3
    _vdi(purge_superseded_after_days=7)
    with session_scope() as s:
        out = correlation.sync_asset_presence(s)
        assert out["vdi_merged"] == 2
    assert _asset_counts() == {"active": 1}
    with session_scope() as s:
        asset = s.execute(select(Asset)).scalar_one()
        assert {i.asset_id for i in s.execute(select(Issue)).scalars()} == {asset.id}  # issues followed the device
        assert s.execute(select(func.count()).select_from(SourceRecord)).scalar_one() == 3
        s.execute(text("update source_records set missing_since = now() - interval '8 days' where missing_since is not null"))
    with session_scope() as s:
        assert correlation.sync_asset_presence(s)["vdi_purged"] == 1  # the old incarnation, 8 days gone
        assert sorted(r.source_id for r in s.execute(select(SourceRecord)).scalars()) == ["2", "9"]


def test_vdi_desktops_are_not_expected_in_the_rmm(instance):
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, CheckState, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="RMM", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_rmm", name="Devices missing from the RMM", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["virtual_machine", "physical_server"], "required_type": "fake2", "severity": "warning"},
                              warning=None, critical=None, freshness_minutes=120))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    _vdi(("vdi-", "w11vd"), exempt_checks=["coverage.test_rmm"])
    empty = CategoryResult(source_reported_count=0)
    FakeConnector.script = {"alerts": empty, "volumes": empty, "devices": CategoryResult(records=[
        device(1, "VDI-001", asset_type="virtual_machine"), device(2, "W11VD-0099", asset_type="virtual_machine"),
        device(3, "REAL-SERVER")], source_reported_count=3)}
    collect(instance)
    FakeConnector.script["devices"] = empty
    collect(b_id)
    with session_scope() as s:
        coverage.evaluate_coverage(s)
        st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                       .where(CheckDefinition.key == "coverage.test_rmm")).scalar_one()
        assert (st.assessed_count, st.affected_count) == (1, 1)
        assert [i.title for i in s.execute(select(Issue).where(Issue.check_id == st.check_id)).scalars()] == ["Devices missing from the RMM: REAL-SERVER"]


def test_vdi_setting_validation(client):
    from tests.helpers import login
    login(client, "administrator")
    assert client.put("/api/settings/vdi", json={"value": {"name_prefixes": ["x"]}}).status_code == 400  # too short: would match half the estate
    assert client.put("/api/settings/vdi", json={"value": {"name_prefixes": "vdi"}}).status_code == 400
    r = client.put("/api/settings/vdi", json={"value": {"name_prefixes": [" VDI- ", "W11VD"], "purge_superseded_after_days": 14}})
    assert r.status_code == 200 and r.json()["value"]["name_prefixes"] == ["VDI-", "W11VD"]
    assert "coverage.vm_endpoint_protection" in r.json()["value"]["exempt_checks"]
    assert r.json()["value"]["exempt_platforms"] == ["trend_vision_one"]
    login(client, "it_manager")
    assert client.put("/api/settings/vdi", json={"value": {"name_prefixes": []}}).status_code == 403


def test_vm_seen_by_an_agent_platform_is_matched_to_its_vcenter_vm_by_bios_uuid(instance):
    """Seen live: HQ-FS-01 as one asset from vCenter and another from the RMM/security agent. The
    agent platforms report the VM's BIOS UUID as a 'VMware-…' serial; vCenter reports the UUID."""
    from app.integrations.base import Record
    b = _two_instances(instance)
    with session_scope() as s:
        s.add(AssetMatchingRule(name="agent ↔ hypervisor by BIOS UUID", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "bios_uuid", "target_anchor": "vmware_bios_uuid",
                                             "transforms": ["normalise_uuid"], "required": True}]))
    FakeConnector.script["devices"] = CategoryResult(records=[Record(
        kind="device", source_id="vm-101", name="HQ-FS-01", asset_type="virtual_machine",
        identifiers={"vmware_bios_uuid": "4234CF9C-4F9D-17BA-1022-B42CA760FEC2", "vm_name": "HQ-FS-01"}, attributes={})],
        source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[Record(
        kind="device", source_id="agent-7", name="hq-fs-01", asset_type="physical_server",
        identifiers={"serial_number": "VMware-42 34 cf 9c 4f 9d 17 ba-10 22 b4 2c a7 60 fe c2", "hostname": "hq-fs-01"},
        attributes={})], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        from app.models import Asset
        recs = s.execute(select(SourceRecord)).scalars().all()
        assert len({r.asset_id for r in recs}) == 1
        assert s.get(Asset, recs[0].asset_id).asset_type == "virtual_machine"


def test_vdi_desktops_are_left_out_of_trend_checks_even_on_installs_that_saved_the_setting_earlier(instance):
    from app.engines import naming
    from app.models import CheckDefinition, CheckState, Issue
    # a setting saved by the release before Trend exemptions existed
    _vdi(("vdi-",), exempt_checks=["coverage.security_agent_rmm", "coverage.intune_windows_rmm"])
    with session_scope() as s:
        cfg = naming.settings(s)
        assert {"coverage.vm_endpoint_protection", "coverage.ninjaone_endpoint_protection",
                "coverage.ninjaone_server_protection"} <= set(cfg["exempt_checks"])
        assert cfg["exempt_platforms"] == ["trend_vision_one"]
    # the platform's own device checks: here the test platform stands in for Trend
    _vdi(("vdi-",), exempt_platforms=["fake"])
    old = (utcnow() - timedelta(hours=5)).isoformat()
    FakeConnector.script["devices"] = CategoryResult(records=[
        device(1, "VDI-001", asset_type="virtual_machine", last_contact_at=old),
        device(2, "REAL-SRV", last_contact_at=old)], source_reported_count=2)
    collect(instance)
    with session_scope() as s:
        st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                       .where(CheckDefinition.key == "fake.device.offline")).scalar_one()
        assert (st.assessed_count, st.affected_count) == (1, 1)
        assert [i.title for i in s.execute(select(Issue)).scalars()] == ["Device offline: REAL-SRV"]


def test_trend_protection_status_check_no_longer_claims_protection_is_disabled():
    from app.models import CheckDefinition
    with session_scope() as s:
        c = s.execute(select(CheckDefinition).where(CheckDefinition.key == "trend_vision_one.endpoint.protection_status")).scalar_one()
        # Trend documents eppAgent.status as the protection agent's connectivity, not "protection enabled"
        assert "disabled" not in c.name.lower() and "not connected" in c.name.lower()
        assert c.spec["critical"] == [] and c.spec["warning"] == ["off"]
        assert c.applicability == [{"field": "edr_connectivity", "op": "eq", "value": "connected"}]  # offline machines are not assessed


def test_disabled_tls_verification_is_a_warning_that_does_not_lower_data_assurance(instance):
    from app.models import AssuranceResult, IntegrationInstance
    with session_scope() as s:
        s.get(IntegrationInstance, instance).config = {"base_url": "https://fake.corp.example", "verify_tls": False}
    FakeConnector.script["devices"] = CategoryResult(records=[device(i) for i in range(3)], source_reported_count=3)
    out = collect(instance)
    assert out.status == "success"
    with session_scope() as s:
        run = s.get(CollectionRun, out.run_id)
        assert any("TLS certificate verification is disabled" in w for w in run.warnings)  # still visible on the run
        a = s.execute(select(AssuranceResult).where(AssuranceResult.run_id == out.run_id)).scalar_one()
        assert a.status == "verified" and a.exceptions == []
        assert a.evidence["notices"] == ["TLS certificate verification is disabled for this instance"]


def test_two_multi_platform_assets_for_the_same_vm_are_merged_and_the_merge_can_be_undone(instance):
    """Seen live: HQ-1T-41 as one asset from vCenter + Veeam and another from NinjaOne + Trend. Both
    halves were linked before the BIOS UUID joined them, and neither was a single-record asset."""
    from app.integrations.base import Record
    from app.models import Asset, AssetMatchingDecision
    ids = [instance, *(_two_instances(instance, f"Fake {n}") for n in "BCD")]
    shapes = [  # hypervisor, backup, RMM agent, security agent
        ("vm-41", "virtual_machine", {"vmware_bios_uuid": "421954AD-98BF-72BB-7FCB-5D7F80BAEC4C", "vm_name": "HQ-1T-41"}),
        ("bk-41", "virtual_machine", {"vm_name": "HQ-1T-41"}),
        ("rmm-41", "virtual_machine", {"serial_number": "VMware-42 19 54 ad 98 bf 72 bb-7f cb 5d 7f 80 ba ec 4c", "hostname": "hq-1t-41"}),
        ("sec-41", "virtual_machine", {"hostname": "hq-1t-41"}),
    ]
    for inst, (sid, at, idents) in zip(ids, shapes, strict=True):
        FakeConnector.script["devices"] = CategoryResult(records=[Record(
            kind="device", source_id=sid, name="HQ-1T-41", asset_type=at, identifiers=idents, attributes={})],
            source_reported_count=1)
        collect(inst)
    actor = audit.Actor(None, "admin")
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert len({r.asset_id for r in by.values()}) == 4
        correlation.manual_link(s, by["bk-41"], s.get(Asset, by["vm-41"].asset_id), actor)
        correlation.manual_link(s, by["sec-41"], s.get(Asset, by["rmm-41"].asset_id), actor)
        s.add(AssetMatchingRule(name="agent ↔ hypervisor by BIOS UUID", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "bios_uuid", "target_anchor": "vmware_bios_uuid",
                                             "transforms": ["normalise_uuid"], "required": True}]))
    with session_scope() as s:
        assert correlation.apply_rules(s, actor)["merged"] == 1
    with session_scope() as s:
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 1
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 1
        d = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.decision == "auto_merged")).scalar_one()
        assert len(d.reason["moved_record_ids"]) == 2 and d.reason["rule"] == "agent ↔ hypervisor by BIOS UUID"
        correlation.revert_decision(s, d, actor)  # transparent and reversible
    with session_scope() as s:
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 2
        assert correlation.apply_rules(s, actor)["merged"] == 0  # an engineer undid it: not merged again
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 2


def test_assets_holding_records_from_the_same_platform_are_never_merged_automatically(instance):
    from app.integrations.base import Record
    from app.models import Asset
    b = _two_instances(instance)
    uuid_ = "421954AD-98BF-72BB-7FCB-5D7F80BAEC4C"
    for inst, recs in ((instance, [("a1", {"vmware_bios_uuid": uuid_}), ("a2", {"hostname": "clone"})]),
                       (b, [("b1", {"hostname": "orig"}), ("b2", {"bios_uuid": uuid_})])):
        FakeConnector.script["devices"] = CategoryResult(records=[Record(
            kind="device", source_id=sid, name=sid, asset_type="virtual_machine", identifiers=i, attributes={})
            for sid, i in recs], source_reported_count=2)
        collect(inst)
    actor = audit.Actor(None, "admin")
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        correlation.manual_link(s, by["b1"], s.get(Asset, by["a1"].asset_id), actor)  # asset 1: a1 + b1
        correlation.manual_link(s, by["b2"], s.get(Asset, by["a2"].asset_id), actor)  # asset 2: a2 + b2
        s.add(AssetMatchingRule(name="bios", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "bios_uuid", "target_anchor": "vmware_bios_uuid",
                                             "transforms": ["normalise_uuid"], "required": True}]))
    with session_scope() as s:
        assert correlation.apply_rules(s, actor)["merged"] == 0
        assert len({r.asset_id for r in s.execute(select(SourceRecord)).scalars()}) == 2


def test_phones_and_tablets_are_never_reported_as_missing_an_agent(instance):
    """iOS / iPadOS / Android devices from Intune or Entra never run the RMM or security agent - even
    when a device-category mapping has given one a computer asset type."""
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap, coverage
    from app.models import CheckDefinition, CheckState, IntegrationInstance, Issue
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name="RMM", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(CheckDefinition(key="coverage.test_rmm", name="Devices missing from RMM", integration_type="fake",
                              category="coverage", record_kind="*", evaluator="coverage",
                              spec={"population_asset_types": ["windows_laptop", "iphone"], "required_type": "fake2",
                                    "severity": "warning"}, warning=None, critical=None, freshness_minutes=120))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    FakeConnector.script = {"devices": CategoryResult(records=[
        device(1, "LT-1", asset_type="windows_laptop"),
        device(2, "Sam's iPhone", asset_type="iphone"),
        device(3, "Mis-mapped iPad", asset_type="windows_laptop", platform="ios"),
        device(4, "Pixel", asset_type="windows_laptop", os_name="Android")], source_reported_count=4),
        "alerts": CategoryResult(source_reported_count=0), "volumes": CategoryResult(source_reported_count=0)}
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(source_reported_count=0)
    collect(b_id)
    with session_scope() as s:
        coverage.evaluate_coverage(s)
    with session_scope() as s:
        st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                       .where(CheckDefinition.key == "coverage.test_rmm")).scalar_one()
        assert (st.assessed_count, st.affected_count) == (1, 1)
        assert [i.title for i in s.execute(select(Issue).where(Issue.technical_state == "open")).scalars()] == \
            ["Devices missing from RMM: LT-1"]


def test_a_category_collected_every_six_hours_is_not_stale_between_its_scheduled_runs(instance):
    """Seen live: 'stale' warnings that cleared on every manual sync. Categories scheduled hourly or every
    six hours were being judged against a fixed 60 minute limit, so they were stale most of the time."""
    from app.engines import assurance, checks
    from app.models import AssuranceResult, CollectionSchedule, IntegrationInstance
    assert checks.freshness_limit(15, 60) == 60 and checks.freshness_limit(60, 60) == 105
    assert checks.freshness_limit(360, 60) == 555 and checks.freshness_limit(None, 60) == 60
    assert checks.freshness_limit(15, 240) == 240  # a longer configured limit is still honoured
    with session_scope() as s:
        s.execute(update(CollectionSchedule).where(CollectionSchedule.instance_id == instance,
                                                    CollectionSchedule.category == "devices").values(interval_minutes=360))
    FakeConnector.script["devices"] = CategoryResult(records=[device(1)], source_reported_count=1)
    collect(instance)

    def state(at):
        with session_scope() as s:
            assurance.freshness_sweep(s, at)
            inst = s.get(IntegrationInstance, instance)
            a = s.execute(select(AssuranceResult.status).where(AssuranceResult.is_latest.is_(True), AssuranceResult.instance_id == instance,
                                                                AssuranceResult.category == "devices")).scalar_one()
            return a, checks.data_condition(s, inst, "devices", 60, at)[0]

    assert state(utcnow() + timedelta(hours=5)) != ("stale", "stale") and state(utcnow() + timedelta(hours=5))[1] == "ok"
    assert state(utcnow() + timedelta(hours=5))[0] != "stale"
    assert state(utcnow() + timedelta(hours=10)) == ("stale", "stale")  # a scheduled run really was missed


def test_ages_in_issue_titles_read_in_hours_and_days():
    from types import SimpleNamespace as NS

    from app.engines.issues import _title, humanise_minutes
    assert [humanise_minutes(m) for m in (1, 45.4, 89, 90, 600, 2879, 2880, 455020.5)] == \
        ["1 minute", "45 minutes", "89 minutes", "2 hours", "10 hours", "48 hours", "2 days", "316 days"]
    rec = NS(name="HQ-CV-01", source_id="x")

    def title(spec, value):
        return _title(NS(check=NS(spec=spec, name="chk"), instance=NS(name="i")), NS(record=rec, value=value, threshold=None))

    age = {"value_type": "age_minutes", "title": "Latest restore point for {name} is {value} minutes old"}
    assert title(age, 455020.5) == "Latest restore point for HQ-CV-01 is 316 days old"
    assert title(age, 30) == "Latest restore point for HQ-CV-01 is 30 minutes old"
    assert title({"value_type": "age_minutes", "title": "{name} last contacted {value} min ago"}, 200) == "HQ-CV-01 last contacted 3 hours ago"
    # other kinds of value are left exactly as they are
    assert title({"value_type": "number", "title": "{name} has {value} minutes of lag"}, 500) == "HQ-CV-01 has 500 minutes of lag"


def test_open_issues_are_reworded_at_start_up_without_waiting_for_the_next_evaluation(instance):
    from app.engines import bootstrap
    from app.models import CheckDefinition, Issue
    with session_scope() as s:
        s.add(CheckDefinition(key="fake.device.age", name="Device contact age", integration_type="fake", category="devices",
                              record_kind="device", evaluator="threshold", warning=60, critical=None, freshness_minutes=120,
                              spec={"field": "last_contact_at", "value_type": "age_minutes", "operator": "gt",
                                    "title": "{name} last made contact {value} minutes ago"}))
    old = (utcnow() - timedelta(days=316)).isoformat()
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "OLD-SRV", last_contact_at=old)], source_reported_count=1)
    collect(instance)
    with session_scope() as s:
        issue = s.execute(select(Issue).where(Issue.title.like("OLD-SRV last made contact%"))).scalar_one()
        assert issue.title == "OLD-SRV last made contact 316 days ago"
        issue.title = "OLD-SRV last made contact 455020.5 minutes ago"  # as written by the release before
        value = issue.evidence["value"]
    with session_scope() as s:
        assert bootstrap.seed(s)["issue_titles_reworded"] == 1
    with session_scope() as s:
        issue = s.execute(select(Issue).where(Issue.title.like("OLD-SRV last made contact%"))).scalar_one()
        assert issue.title == "OLD-SRV last made contact 316 days ago" and issue.evidence["value"] == value
        assert bootstrap.seed(s)["issue_titles_reworded"] == 0


def _other_platform(name: str = "Other platform"):
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap
    from app.models import IntegrationInstance
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake2", name=name, config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.flush()
        bootstrap.sync_schedules(s, b)
        return b.id


def test_a_vm_whose_vcenter_is_not_connected_is_still_joined_across_the_other_platforms(instance, any_platform_rules):
    """Seen live: PH-WDS-01 as three assets - backup, storage and RMM/security agent. Every shipped rule
    joined platforms through vCenter, and that VM's vCenter record did not exist."""
    from app.integrations.base import Record
    from app.models import Asset, AssetMatchingDecision
    storage, agent = _two_instances(instance, "Storage"), _other_platform("Agent")

    def one(inst, sid, idents, at="virtual_machine", name="PH-WDS-01"):
        FakeConnector.script["devices"] = CategoryResult(records=[Record(
            kind="device", source_id=sid, name=name, asset_type=at, identifiers=idents, attributes={})], source_reported_count=1)
        collect(inst)

    one(instance, "bk-1", {"vmware_moref": "vm-501", "vm_name": "PH-WDS-01"})                        # backup
    one(storage, "st-1", {"vmware_moref": "VM-501", "vm_name": "ph-wds-01", "vmware_instance_uuid": "5019AAAA-1"})  # storage
    one(agent, "ag-1", {"hostname": "ph-wds-01", "serial_number": "VMware-42 24 7d b9 de 2a 95 0f-cc 02 0f 03 b6 55 0d 4f"},
        at="physical_server", name="ph-wds-01.domain.local")                                        # RMM / security agent
    with session_scope() as s:
        recs = s.execute(select(SourceRecord)).scalars().all()
        assert len({r.asset_id for r in recs}) == 1
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 1
        used = set(s.execute(select(AssetMatchingDecision.reason["rule"].astext).where(
            AssetMatchingDecision.decision == "auto_linked")).scalars())
        assert used == {"Any platform: same VM reference + VM name", "Servers and VMs: computer name = VM name"}


def test_same_computer_name_never_joins_workstations_and_several_candidates_only_suggest(instance, any_platform_rules):
    from app.models import AssetMatchingDecision
    other = _other_platform()
    FakeConnector.script["devices"] = CategoryResult(records=[
        device(1, "LT-0001", asset_type="windows_laptop", serial="A1"),          # workstation: names are reused
        device(2, "srv-dup", serial="A2"), device(3, "srv-dup", serial="A3"),    # two servers share a name
        device(4, "srv-one", serial="A4")], source_reported_count=4)
    collect(instance)
    FakeConnector2 = __import__("tests.helpers", fromlist=["FakeConnector2"]).FakeConnector2
    FakeConnector2.script["devices"] = CategoryResult(records=[
        device(11, "lt-0001", asset_type="windows_laptop", serial="B1"), device(12, "SRV-DUP", serial="B2"),
        device(14, "SRV-ONE.corp.example", serial="B4")], source_reported_count=3)
    collect(other)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["11"].asset_id != by["1"].asset_id                      # laptops are not joined on a name
        assert by["12"].asset_id not in (by["2"].asset_id, by["3"].asset_id)  # ambiguous: left for an engineer
        assert by["14"].asset_id == by["4"].asset_id                      # exactly one server with that name
        pending = s.execute(select(AssetMatchingDecision.decision).where(
            AssetMatchingDecision.status == "pending", AssetMatchingDecision.source_record_id == by["12"].id)).scalars().all()
        assert pending == ["ambiguous"]


def test_esxi_host_joins_the_agent_record_of_the_same_name_and_a_vmware_serial_makes_a_vm(instance, any_platform_rules):
    """Seen live: hq-vs-08 as a vCenter host and again as a security-platform entry; and a VM that an agent
    platform had classed as a laptop."""
    from app.integrations.base import Record
    from app.models import Asset
    other = _other_platform()
    FakeConnector.script["devices"] = CategoryResult(records=[Record(
        kind="device", source_id="host-8", name="hq-vs-08.domain.local", asset_type="vmware_host",
        identifiers={"hostname": "hq-vs-08", "serial_number": "304D2J2"}, attributes={})], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[
        Record(kind="device", source_id="t-8", name="hq-vs-08", asset_type="physical_server", identifiers={"hostname": "hq-vs-08"}, attributes={}),
        Record(kind="device", source_id="t-9", name="HQ-WI-01", asset_type="windows_laptop",
               identifiers={"hostname": "hq-wi-01", "serial_number": "VMware-42 19 d4 e9 20 b8 44 f0-3c 3d 56 fe 80 00 00 01"}, attributes={})],
        source_reported_count=2)
    collect(other)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert by["t-8"].asset_id == by["host-8"].asset_id
        assert s.get(Asset, by["host-8"].asset_id).asset_type == "vmware_host"
        assert by["t-9"].asset_type == "virtual_machine" and s.get(Asset, by["t-9"].asset_id).asset_type == "virtual_machine"


def test_out_of_date_is_only_reported_after_its_allowance_and_only_for_devices_that_have_been_online(instance, monkeypatch):
    """The rule asked for on the agent screen: ignore anything out of date for less than the allowance, and
    do not blame a device that has not been online - in its security platform or its RMM - to update."""
    from app.engines import liveness
    from app.engines.collection import FIRST_SEEN
    from app.models import CheckDefinition, CheckState, Issue
    monkeypatch.setattr(liveness, "LIVE_PLATFORMS", ("fake", "fake2"))
    rmm = _other_platform("RMM")
    with session_scope() as s:
        s.add(AssetMatchingRule(name="serial across", source_type="fake", target_type="fake2", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
        s.add(CheckDefinition(key="fake.device.agent", name="Agent out of date", integration_type="fake", category="devices",
                              record_kind="device", evaluator="state", warning=None, critical=None, freshness_minutes=120,
                              spec={"field": "agent_state", "healthy": ["current"], "warning": ["old"], "critical": [],
                                    "missing": "not_applicable", "grace": {"fields": ["old_since"], "days": 7}},
                              applicability=[{"field": "@last_live_at", "op": "within_days", "value": 7}]))
    long_ago = (utcnow() - timedelta(days=20)).isoformat()

    def collect_devices():
        FakeConnector.script["devices"] = CategoryResult(records=[
            device(1, "ONLINE-OLD", agent_state="old", old_since=FIRST_SEEN, serial="S1"),
            device(2, "OFFLINE-OLD", agent_state="old", old_since=FIRST_SEEN, last_contact_at=long_ago, serial="S2"),
            device(3, "SEEN-BY-RMM", agent_state="old", old_since=FIRST_SEEN, last_contact_at=long_ago, serial="S3"),
            device(4, "FINE", agent_state="current", old_since=None, serial="S4")], source_reported_count=4)
        liveness.reset_cache()
        collect(instance)

    def state():
        with session_scope() as s:
            st = s.execute(select(CheckState).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                           .where(CheckDefinition.key == "fake.device.agent")).scalar_one()
            titles = sorted(i.title for i in s.execute(select(Issue).where(Issue.technical_state == "open")).scalars()
                            if i.title.startswith("Agent out of date"))
            return st.assessed_count, st.affected_count, titles

    collect_devices()  # first sighting: "old since now" -> inside the allowance, nothing raised
    assert state() == (2, 0, [])  # the two long-offline devices are not assessed at all
    with session_scope() as s:  # ten days pass
        since = (utcnow() - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for r in s.execute(select(SourceRecord).where(SourceRecord.source_id.in_(["1", "2", "3"]))).scalars():
            r.attributes = {**r.attributes, "old_since": since}
    collect_devices()  # still old: the first-seen time is carried forward, not reset
    with session_scope() as s:
        assert s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one().attributes["old_since"] == since
    assert state() == (2, 1, ["Agent out of date: ONLINE-OLD"])
    # the RMM has seen device 3 today although its security agent has been silent for 20 days
    FakeConnector.script["devices"] = CategoryResult(records=[device(33, "seen-by-rmm", serial="S3")], source_reported_count=1)
    collect(rmm)
    collect_devices()
    assert state() == (3, 2, ["Agent out of date: ONLINE-OLD", "Agent out of date: SEEN-BY-RMM"])


def test_currency_checks_use_the_allowance_set_for_the_device_class(instance):
    """Servers and workstations have their own tolerances, changed in System Settings."""
    from app.engines import currency, liveness
    from app.models import CheckDefinition, Issue, SystemSetting
    with session_scope() as s:
        s.add(CheckDefinition(key="fake.device.currency", name="Agent out of date", integration_type="fake", category="devices",
                              record_kind="device", evaluator="state", warning=None, critical=None, freshness_minutes=120,
                              spec={"field": "agent_state", "healthy": ["current"], "warning": ["old"], "critical": [],
                                    "missing": "not_applicable", "currency": "agent", "since_fields": ["old_since"]}))
    since = (utcnow() - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    gone = (utcnow() - timedelta(days=30)).isoformat()

    def run():
        FakeConnector.script["devices"] = CategoryResult(records=[
            device(1, "SRV", agent_state="old", old_since=since, endpoint_class="server"),
            device(2, "WKS", agent_state="old", old_since=since, endpoint_class="workstation"),
            device(3, "WKS-OFF", agent_state="old", old_since=since, endpoint_class="workstation", last_contact_at=gone)],
            source_reported_count=3)
        liveness.reset_cache()
        collect(instance)
        with session_scope() as s:
            return sorted(i.title for i in s.execute(select(Issue).where(Issue.technical_state == "open")).scalars()
                          if i.title.startswith("Agent out of date"))

    assert run() == []  # 5 days out of date: inside the default 7 days for both classes
    with session_scope() as s:
        s.merge(SystemSetting(key=currency.SETTING_KEY, value={"server": {"agent_days": 3, "component_hours": 48},
                                                               "workstation": {"agent_days": 10, "component_hours": 48}}))
    assert run() == ["Agent out of date: SRV"]  # servers now get 3 days, workstations 10
    with session_scope() as s:
        s.merge(SystemSetting(key=currency.SETTING_KEY, value={"server": {"agent_days": 3}, "workstation": {"agent_days": 2}}))
    assert run() == ["Agent out of date: SRV", "Agent out of date: WKS"]  # the workstation offline for 30 days is never blamed


def test_deliberately_skipped_records_do_not_make_a_collection_incomplete(instance):
    """Seen live: stale duplicates left out by the connector made every Trend collection 'partial', and the
    whole list of run notes was printed against every check."""
    from app.engines import checks
    from app.integrations.base import RecordIssue
    from app.models import IntegrationInstance
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1), device(2)], source_reported_count=7,
        skipped=[RecordIssue("device:3", "duplicate name"), RecordIssue("node_class:X", "not devices", {"count": 4})],
        warnings=["3 informational notes about duplicates", "another note"])
    out = collect(instance)
    assert out.status == "success"  # 2 collected + 1 + 4 skipped = the 7 the source reported
    FakeConnector.script["devices"] = CategoryResult(records=[device(1), device(2)], source_reported_count=9,
                                                     skipped=[RecordIssue("device:3", "duplicate name")],
                                                     warnings=["x" * 400, "a note"])
    out = collect(instance)
    assert out.status == "partial"  # six records really are unaccounted for
    with session_scope() as s:
        cond, _u, _l, why = checks.data_condition(s, s.get(IntegrationInstance, instance), "devices", 60, utcnow())
        assert cond == "partial" and "Source reports 9 records but 3 were retrieved (1 of them deliberately skipped)" in why
        assert len(why) < 200 and "more note(s) on the collection run" in why  # one line, not the whole list
