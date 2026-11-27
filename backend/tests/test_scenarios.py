"""The specification's 15 mandatory scenarios (section 31) plus the non-negotiable principles."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.db import session_scope, utcnow
from app.engines import assurance, checks, collection, correlation, issues, reporting
from app.integrations.base import CategoryResult, ConnectionFailed, Record
from app.models import (
    Asset,
    AssuranceResult,
    CheckDefinition,
    CheckState,
    CollectionError,
    CollectionRun,
    DailySnapshot,
    Issue,
    SourceRecord,
    User,
)
from tests.helpers import FakeConnector, collect, device


def _state(key: str) -> str:
    with session_scope() as s:
        return s.execute(select(CheckState.state).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                         .where(CheckDefinition.key == key)).scalar_one()


def _latest_assurance(category="devices") -> AssuranceResult:
    with session_scope() as s:
        return s.execute(select(AssuranceResult).where(AssuranceResult.is_latest.is_(True),
                                                       AssuranceResult.category == category)).scalar_one()


def _issues(**flt) -> list[Issue]:
    with session_scope() as s:
        return list(s.execute(select(Issue).filter_by(**flt)).scalars())


def _vol(i, free):
    return Record(kind="volume", source_id=f"v{i}", name=f"test-vol-{i}", attributes={"free_pct": free})


def test_baseline_verified_and_healthy(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(i) for i in range(50)], source_reported_count=50)
    out = collect(instance)
    assert out.status == "success"
    a = _latest_assurance()
    assert a.status == "verified" and a.received_count == a.persisted_count == 50 and a.evaluated_count == 50
    assert _state("fake.device.offline") == "healthy"


def test_01_source_reports_2000_but_1500_retrieved(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(i) for i in range(1500)], source_reported_count=2000)
    out = collect(instance)
    assert out.status == "partial"
    a = _latest_assurance()
    assert a.status == "partial" and a.expected_count == 2000 and a.received_count == 1500
    assert any(e["code"] == "source_count_mismatch" for e in a.exceptions)
    # incomplete data can never be reported healthy
    assert _state("fake.device.offline") == "unknown"


def test_02_unexpectedly_empty_response(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(i) for i in range(20)], source_reported_count=20)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[])  # API "succeeds" with nothing
    out = collect(instance)
    assert out.status == "partial"
    with session_scope() as s:
        missing = s.execute(select(func.count()).select_from(SourceRecord).where(SourceRecord.missing_since.is_not(None))).scalar_one()
        assert missing == 0, "an unexplained empty response must not mark records missing"
    assert _latest_assurance().status == "partial"
    assert _state("fake.device.offline") == "unknown"


def test_03_previously_healthy_integration_becomes_unreachable(instance):
    old = (utcnow() - timedelta(hours=3)).isoformat()
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, last_contact_at=old), device(2)], source_reported_count=2)
    collect(instance)
    assert len(_issues(technical_state="open")) == 1
    FakeConnector.script["devices"] = ConnectionFailed("no route to host")
    out = collect(instance)
    assert out.status == "failed" and out.retryable
    assert len(_issues(technical_state="open")) == 1, "a failed collection must not resolve issues"
    assert _latest_assurance().status == "failed"
    # still within freshness: last known findings stand; once stale the check is stale, never healthy
    with session_scope() as s:
        s.query(CollectionRun).filter(CollectionRun.status == "success").update(
            {"finished_at": utcnow() - timedelta(hours=5), "started_at": utcnow() - timedelta(hours=5)})
    with session_scope() as s:
        checks.sweep(s)
    assert _state("fake.device.offline") == "stale"
    assert len(_issues(technical_state="open")) == 1


def test_04_critical_issue_persists_without_duplicates(instance):
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 5.0)], source_reported_count=1)
    for _ in range(4):
        collect(instance, "volumes")
    found = _issues()
    assert len(found) == 1
    assert found[0].severity == "critical" and found[0].detection_count == 4 and found[0].recurrence_count == 0


def test_05_resolved_issue_returns_as_recurring(instance):
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 5.0)], source_reported_count=1)
    collect(instance, "volumes")
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 60.0)], source_reported_count=1)
    collect(instance, "volumes")
    i = _issues()[0]
    assert i.technical_state == "resolved" and i.resolution_method == "verified_by_collection"
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 15.0)], source_reported_count=1)
    collect(instance, "volumes")
    found = _issues()
    assert len(found) == 1, "history must be retained on the same issue"
    i = found[0]
    assert i.technical_state == "open" and i.recurrence_count == 1 and i.severity == "warning"
    assert issues.classify(i) == "recurring"


def test_06_two_unrelated_devices_with_same_hostname(instance):
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, "test-kiosk", serial="AAA111"), device(2, "test-kiosk", serial="BBB222")], source_reported_count=2)
    collect(instance)
    with session_scope() as s:
        recs = s.execute(select(SourceRecord)).scalars().all()
        assert len({r.asset_id for r in recs}) == 2, "same hostname alone must never merge devices"


def test_07_laptop_rebuilt_and_re_enrolled(instance):
    """Same hardware serial, new source id (re-enrolment): old record flagged missing, never deleted;
    the new record is not auto-merged into an asset that already has a record from this instance."""
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "test-lt-01", serial="LT001")], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(99, "test-lt-01", serial="LT001")], source_reported_count=1)
    collect(instance)
    with session_scope() as s:
        old = s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one()
        new = s.execute(select(SourceRecord).where(SourceRecord.source_id == "99")).scalar_one()
        assert old.missing_since is not None and new.missing_since is None
        assert new.asset_id is not None and old.asset_id is not None
    a = _latest_assurance()
    assert any(e["code"] == "records_missing" for e in a.exceptions)


def test_08_virtual_machine_renamed(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "test-vm-old")], source_reported_count=1)
    collect(instance)
    with session_scope() as s:
        asset_id = s.execute(select(SourceRecord.asset_id)).scalar_one()
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "test-vm-new")], source_reported_count=1)
    collect(instance)
    with session_scope() as s:
        rec = s.execute(select(SourceRecord)).scalar_one()
        assert rec.asset_id == asset_id, "rename keeps the same canonical asset (stable source id)"
        assert s.get(Asset, asset_id).display_name == "test-vm-new"
        assert s.execute(select(func.count()).select_from(Asset)).scalar_one() == 1


def test_09_accepted_risk_expires(instance):
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 5.0)], source_reported_count=1)
    collect(instance, "volumes")
    with session_scope() as s:
        u = User(entra_oid="x", email="eng@example.test", display_name="Eng", role="engineer")
        s.add(u)
        s.flush()
        i = s.execute(select(Issue)).scalar_one()
        issues.accept_risk(s, i, u, "known, replacement ordered", None, utcnow() + timedelta(days=1), "HD-1001")
        assert i.workflow_state == "accepted_risk" and i.severity == "critical" and i.technical_state == "open"
    with session_scope() as s:
        out = issues.expire_sweep(s, utcnow() + timedelta(days=2))
        assert out["risks_expired"] == 1
    i = _issues()[0]
    assert i.workflow_state == "investigating" and i.technical_state == "open"


def test_10_daily_report_generated_while_integration_unavailable(instance):
    FakeConnector.script["devices"] = ConnectionFailed("down")
    collect(instance)
    with session_scope() as s:
        snap = reporting.generate_daily_report(s)
        assert snap.payload["notice"], "missing data must be called out"
        assert any(r["status"] == "failed" for r in snap.payload["collection_exceptions"])
        assert snap.payload["summary"]["health"]["state"] != "healthy"
        assert reporting.verify_snapshot(snap)
        assert reporting.snapshot_pdf(snap)[:4] == b"%PDF"


def test_11_asset_disappears_from_one_source_but_remains_in_another(instance):
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap
    from app.models import AssetMatchingRule, IntegrationInstance
    with session_scope() as s:
        b = IntegrationInstance(type_key="fake", name="Fake B", config={}, secrets_encrypted=encrypt_secrets({"token": "x"}))
        s.add(b)
        s.add(AssetMatchingRule(name="fake serial", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
        s.flush()
        bootstrap.sync_schedules(s, b)
        b_id = b.id
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "test-srv", serial="S-1"), device(2, serial="S-2")], source_reported_count=2)
    collect(instance)
    collect(b_id)
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one() == 2
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, serial="S-2")], source_reported_count=1)
    collect(instance)  # device 1 vanishes from A only
    with session_scope() as s:
        recs = s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalars().all()
        assert sorted(r.missing_since is not None for r in recs) == [False, True]
        assert len({r.asset_id for r in recs}) == 1
        assert s.get(Asset, recs[0].asset_id).status == "active", "asset is kept; nothing is deleted"


def test_12_admin_api_requires_permission(client):
    from tests.helpers import login
    assert client.get("/api/integrations").status_code == 401
    login(client, "viewer")
    body = {"type_key": "fake", "name": "x", "config": {}}
    assert client.post("/api/integrations", json=body).status_code == 403
    assert client.get("/api/audit").status_code == 403
    assert client.patch("/api/retention/audit_logs", json={"retain_days": 7}).status_code == 403
    login(client, "engineer")
    assert client.post("/api/integrations", json=body).status_code == 403
    assert client.post("/api/correlation/rules", json={}).status_code == 403


def test_13_failure_halfway_through_database_processing(instance, monkeypatch):
    FakeConnector.script["devices"] = CategoryResult(records=[device(i) for i in range(10)], source_reported_count=10)
    collect(instance)

    def boom(s, run_id):
        raise RuntimeError("disk full")
    monkeypatch.setattr(collection, "_post_persist_hook", boom)
    FakeConnector.script["devices"] = CategoryResult(records=[device(i, os_name="Changed") for i in range(30)], source_reported_count=30)
    out = collect(instance)
    assert out.status == "failed"
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(SourceRecord)).scalar_one() == 10, "batch must roll back atomically"
        assert all(r.attributes["os_name"] == "TestOS" for r in s.execute(select(SourceRecord)).scalars())
        run = s.get(CollectionRun, out.run_id)
        assert run.stage == "persist" and run.error_class == "persistence_error"
        assert s.execute(select(func.count()).select_from(CollectionError).where(CollectionError.run_id == out.run_id)).scalar_one() >= 1
    assert _latest_assurance().status == "failed"
    monkeypatch.undo()
    assert collect(instance).status == "success"  # retry is idempotent
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(SourceRecord)).scalar_one() == 30


def test_14_threshold_change_does_not_rewrite_history(instance):
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 15.0)], source_reported_count=1)
    collect(instance, "volumes")
    with session_scope() as s:
        snap = reporting.generate_daily_report(s)
        sid, sha = snap.id, snap.sha256
        before = [c for c in snap.payload["checks"] if c["check_key"] == "fake.volume.free_space"][0]
        assert before["state"] == "warning" and before["thresholds"] == {"warning": 20, "critical": 10}
    with session_scope() as s:
        c = s.execute(select(CheckDefinition).where(CheckDefinition.key == "fake.volume.free_space")).scalar_one()
        c.warning, c.critical = 50, 20
        checks.bump_version(s, c, "tester")
    collect(instance, "volumes")
    assert _state("fake.volume.free_space") == "critical"
    with session_scope() as s:
        snap = s.get(DailySnapshot, sid)
        after = [c for c in snap.payload["checks"] if c["check_key"] == "fake.volume.free_space"][0]
        assert after == before and snap.sha256 == sha and reporting.verify_snapshot(snap)
        assert after["check_version"] == 1
    # and the database refuses to modify the snapshot at all
    from sqlalchemy import text
    with pytest.raises(Exception, match="append-only"), session_scope() as s:
        s.execute(text("update daily_snapshots set payload = '{}'::jsonb"))


def test_15_worker_restart_during_collection(instance):
    FakeConnector.script["volumes"] = CategoryResult(records=[_vol(1, 5.0)], source_reported_count=1)
    collect(instance, "volumes")
    with session_scope() as s:  # simulate a worker killed mid-run: row left "running", lock gone
        s.add(CollectionRun(instance_id=instance, category="volumes", status="running",
                            started_at=utcnow() - timedelta(hours=2)))
    with session_scope() as s:
        assert collection.reap_abandoned(s) == 1
    assert len(_issues(technical_state="open")) == 1, "abandoned run must not resolve anything"
    with session_scope() as s:
        s.add(CollectionRun(instance_id=instance, category="volumes", status="running"))
    assert collect(instance, "volumes").status == "success"  # next run takes over cleanly
    with session_scope() as s:
        assert s.execute(select(func.count()).select_from(CollectionRun).where(CollectionRun.status == "running")).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(CollectionRun).where(CollectionRun.status == "abandoned")).scalar_one() == 2
        assert s.execute(select(func.count()).select_from(SourceRecord)).scalar_one() == 1, "no duplicates"


def test_overlapping_collection_is_prevented(instance):
    from sqlalchemy import text

    from app.core.db import get_engine
    key = collection._lock_key(instance, "devices")
    with get_engine().connect() as c:
        c.execute(text("select pg_advisory_lock(:k)"), {"k": key})
        out = collect(instance)
        c.execute(text("select pg_advisory_unlock(:k)"), {"k": key})
        c.commit()
    assert out.status == "skipped" and out.run_id is None


def test_correlation_is_transparent_and_reversible(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, serial="S-1"), device(2, serial="S-2")], source_reported_count=2)
    collect(instance)
    from app.core import audit
    actor = audit.Actor(None, "tester")
    with session_scope() as s:
        r1, r2 = s.execute(select(SourceRecord).order_by(SourceRecord.id)).scalars().all()
        a1, a2 = s.get(Asset, r1.asset_id), s.get(Asset, r2.asset_id)
        with pytest.raises(ValueError):
            correlation.merge_assets(s, a1, a1, actor)
        d = correlation.merge_assets(s, a2, a1, actor, "same box")
        s.flush()
        assert r2.asset_id == a1.id and a2.status == "merged"
        correlation.revert_decision(s, d, actor)
        s.flush()
        assert r2.asset_id == a2.id and a2.status == "active"
        new = correlation.split_record(s, r1, actor, "wrong")
        assert r1.asset_id == new.id


def test_assurance_unverifiable_without_independent_count(instance):
    FakeConnector.script["devices"] = CategoryResult(records=[device(i) for i in range(5)])  # no source total
    collect(instance)
    a = _latest_assurance()
    assert a.status == "unverifiable" and assurance.STATUS_LABELS[a.status] == "Independent verification unavailable"
