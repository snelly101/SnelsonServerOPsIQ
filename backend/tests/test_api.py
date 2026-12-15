"""API behaviour: authentication, authorisation, CSRF, credential handling, workflows."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.core.db import session_scope, utcnow
from app.integrations.base import CategoryResult, Record
from app.models import AuditLog, IntegrationInstance, Issue
from tests.helpers import FakeConnector, collect, device, login

SECRET = "s3cr3t-token-value"


def _seed(instance):
    old = (utcnow() - timedelta(hours=3)).isoformat()
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1, last_contact_at=old), device(2), device(3)], source_reported_count=3)
    FakeConnector.script["volumes"] = CategoryResult(
        records=[Record(kind="volume", source_id="v1", name="test-vol", attributes={"free_pct": 5.0})], source_reported_count=1)
    collect(instance)
    collect(instance, "volumes")


def test_unauthenticated_and_csrf(client):
    assert client.get("/api/dashboard/summary").status_code == 401
    assert client.get("/healthz").status_code == 200
    login(client, "engineer")
    assert client.get("/api/dashboard/summary").status_code == 200
    del client.headers["X-CSRF-Token"]
    assert client.put("/api/me/preferences", json={"preferences": {}}).status_code == 403
    r = client.get("/api/auth/me").json()
    assert r["role"] == "engineer" and "issues.write" in r["permissions"]


def test_dev_login_is_refused_in_production(client, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert client.post("/api/auth/dev-login", json={"email": "a@example.test", "role": "administrator"}).status_code == 404
    import pytest
    with pytest.raises(RuntimeError, match="DEV_AUTH"):
        get_settings().validate_for_runtime()


def test_security_headers(client):
    r = client.get("/api/auth/config")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'none'" in r.headers["Content-Security-Policy"] and r.headers["X-Request-ID"]


def test_every_read_endpoint_responds(client, instance):
    _seed(instance)
    login(client, "administrator")
    with session_scope() as s:
        from app.engines import reporting
        snap_id = reporting.generate_daily_report(s).id
        issue_id = s.execute(select(Issue.id)).scalars().first()
    from app.models import Asset, AssuranceResult, CheckDefinition, CollectionRun, SourceRecord
    with session_scope() as s:
        asset_id = s.execute(select(Asset.id)).scalars().first()
        rec_id = s.execute(select(SourceRecord.id)).scalars().first()
        check_id = s.execute(select(CheckDefinition.id).where(CheckDefinition.key == "fake.device.offline")).scalar_one()
        run_id = s.execute(select(CollectionRun.id)).scalars().first()
        a_id = s.execute(select(AssuranceResult.id)).scalars().first()
    paths = [
        "/api/meta", "/api/dashboard/summary", "/api/dashboard/trends", "/api/timeline", "/api/search?q=test",
        "/api/app-health", "/api/settings", "/api/audit", "/api/audit/verify", "/api/users", "/api/role-mappings",
        "/api/retention", "/api/notifications/channels", "/api/notifications/rules", "/api/notifications/deliveries",
        "/api/maintenance-windows", "/api/exclusions", "/api/integrations", f"/api/integrations/{instance}",
        "/api/capability-matrix", "/api/runs", f"/api/runs/{run_id}", "/api/records?integration_type=fake&sort=-attr.free_pct",
        "/api/records?f.os_name=testos&f.free_pct__null=true", "/api/records/facets", "/api/records/breakdown?field=os_name",
        f"/api/records/{rec_id}", "/api/records?format=csv", "/api/checks", f"/api/checks/{check_id}",
        f"/api/checks/{check_id}/history", "/api/daily/checks", "/api/daily/reviews", "/api/assurance", f"/api/assurance/{a_id}",
        f"/api/assurance/history?instance_id={instance}&category=devices", "/api/issues", "/api/issues?format=csv",
        "/api/issues?classification=new&has_ticket=false&severity=critical&sort=-severity,title", f"/api/issues/{issue_id}",
        "/api/tickets", "/api/reports", f"/api/reports/{snap_id}", f"/api/reports/{snap_id}/pdf",
        f"/api/reports/{snap_id}/csv?section=issues", "/api/report-schedules", "/api/assets", "/api/assets?format=csv",
        "/api/assets?has=fake&missing=ninjaone&q=test", "/api/assets/coverage", "/api/assets/duplicates",
        f"/api/assets/{asset_id}", "/api/correlation/decisions", "/api/correlation/rules", "/api/correlation/precedence",
        "/api/inventory/changes", "/api/views?page=issues",
    ]
    for p in paths:
        r = client.get(p)
        assert r.status_code == 200, f"{p} -> {r.status_code} {r.text[:300]}"
    r = client.get("/api/records?kind=volume&f.free_pct__lt=10")
    assert r.status_code == 200 and r.json()["total"] == 1
    assert client.get("/api/records?kind=volume&f.free_pct__gte=10").json()["total"] == 0
    assert client.get("/api/records?f.os_name__gt=1").json()["total"] == 0  # non-numeric values never match, never 500
    assert client.get("/api/records?q=SN000001").json()["total"] == 1  # identifier search
    assert client.get("/api/issues?sort=-ninjaone_last_contact_at").status_code == 200
    assert "ninjaone_last_contact_at" in client.get("/api/issues").json()["items"][0]
    first = client.get("/api/issues").json()["items"][0]
    assert "asset_name" in first and (first["asset_name"] is not None) == (first["asset_id"] is not None)
    assert "ninjaone_last_contact_at" in client.get("/api/issues?format=csv").text.splitlines()[0]
    assert client.get("/api/records?kind=device&f.last_contact_at__older_than_days=0.05").json()["total"] == 1  # the 3h-old one
    assert client.get("/api/records?kind=device&f.last_contact_at__within_days=0.05").json()["total"] == 2
    assert client.get("/api/records?kind=device&f.os_name__older_than_days=90").json()["total"] == 0  # not a timestamp: never "old"
    assert client.get("/api/records?f.last_contact_at__older_than_days=abc").status_code == 400
    assert client.get("/api/records?sort=password").status_code == 400
    assert client.get("/api/records?f.a';drop table x;--=1").status_code == 400


def test_credentials_are_never_returned_or_logged_in_audit(client, instance):
    login(client, "administrator")
    r = client.post("/api/integrations", json={"type_key": "fake", "name": "Fake API", "config": {"base_url": "https://fake.corp.example"},
                                               "secrets": {"token": SECRET}})
    assert r.status_code == 200 and SECRET not in r.text and r.json()["secrets_fields"] == ["token"]
    iid = r.json()["id"]
    assert client.post("/api/integrations", json={"type_key": "fake", "name": "bad", "config": {"nope": 1}}).status_code == 422
    assert client.post(f"/api/integrations/{iid}/credentials", json={"secrets": {"password": "x"}}).status_code == 400
    r = client.post(f"/api/integrations/{iid}/credentials", json={"secrets": {"token": "rotated-" + SECRET}})
    assert r.status_code == 200 and SECRET not in r.text
    for p in (f"/api/integrations/{iid}", "/api/integrations", "/api/audit?page_size=200"):
        assert SECRET not in client.get(p).text
    with session_scope() as s:
        inst = s.get(IntegrationInstance, __import__("uuid").UUID(iid))
        assert SECRET.encode() not in bytes(inst.secrets_encrypted)  # encrypted at rest
        actions = set(s.execute(select(AuditLog.action)).scalars())
        assert {"integration.create", "integration.credentials_rotated"} <= actions
    assert client.delete(f"/api/integrations/{iid}").status_code == 200
    with session_scope() as s:
        assert s.get(IntegrationInstance, __import__("uuid").UUID(iid)).secrets_encrypted is None


def test_issue_workflow_keeps_technical_severity(client, instance):
    _seed(instance)
    login(client, "engineer", "eng@example.test")
    items = client.get("/api/issues?severity=critical").json()["items"]
    assert len(items) == 2
    iid = items[0]["id"]
    r = client.post(f"/api/issues/{iid}/actions", json={"action": "acknowledge"}).json()
    assert r["workflow_state"] == "acknowledged" and r["severity"] == "critical" and r["technical_state"] == "open"
    # ticket reference: recorded, linked to several issues, resolves nothing
    ids = [i["id"] for i in items]
    assert client.post("/api/issues/bulk", json={"ids": ids, "action": "ticket", "ticket_number": "HD-12345",
                                                 "ticket_url": "https://helpdesk.example.test/t/12345"}).status_code == 200
    assert client.post("/api/issues/bulk", json={"ids": ids, "action": "ticket", "ticket_number": "x y"}).status_code == 422
    after = client.get("/api/issues?ticket=HD-12345").json()["items"]
    assert len(after) == 2 and all(i["technical_state"] == "open" and i["severity"] == "critical" for i in after)
    assert client.get("/api/tickets?multiple=true").json()["items"][0]["issue_count"] == 2
    assert client.get("/api/issues?has_ticket=false").json()["total"] == 0
    # accepted risk needs reason + future expiry
    assert client.post(f"/api/issues/{iid}/actions", json={"action": "accept_risk", "reason": ""}).status_code == 422
    exp = (utcnow() + timedelta(days=7)).isoformat()
    r = client.post(f"/api/issues/{iid}/actions", json={"action": "accept_risk", "reason": "vendor fix due", "expires_at": exp}).json()
    assert r["workflow_state"] == "accepted_risk" and r["technical_state"] == "open" and r["classification"] == "accepted_risk"
    # engineers cannot administratively resolve
    assert client.post(f"/api/issues/{iid}/actions", json={"action": "resolve", "note": "gone"}).status_code == 403
    assert client.get("/api/dashboard/summary").json()["issues"]["critical"] == 2


def test_daily_review_sign_off_changes_nothing(client, instance):
    _seed(instance)
    login(client, "engineer")
    before = client.get("/api/dashboard/summary").json()["issues"]
    assert client.post("/api/daily/review/start").status_code == 200
    r = client.post("/api/daily/review/complete", json={"notes": "checked"}).json()
    assert r["state"] in ("completed_with_outstanding", "incomplete_collection_failures")
    assert r["summary"]["outstanding_issues"] == before["open"]
    assert client.get("/api/dashboard/summary").json()["issues"] == before
    assert client.post("/api/daily/review/complete", json={"notes": "again"}).status_code == 409
    login(client, "viewer")
    assert client.post("/api/daily/review/start").status_code == 403


def test_check_policy_precedence_and_versioning(client, instance):
    _seed(instance)
    login(client, "it_manager")
    cid = [c for c in client.get("/api/checks?integration_type=fake").json() if c["key"] == "fake.volume.free_space"][0]["id"]
    assert client.put(f"/api/checks/{cid}/policies", json={"scope_type": "organisation", "warning": 4, "critical": 2}).status_code == 200
    collect(instance, "volumes")
    assert client.get("/api/issues?state=open&q=test-vol").json()["total"] == 0  # org policy relaxed the threshold
    assert client.put(f"/api/checks/{cid}/policies", json={"scope_type": "instance", "scope_ref": str(instance),
                                                           "warning": 50, "critical": 40}).status_code == 200
    collect(instance, "volumes")
    assert client.get("/api/issues?state=open&q=test-vol").json()["items"][0]["severity"] == "critical"  # instance beats org
    d = client.get(f"/api/checks/{cid}").json()
    assert d["version"] == 3 and [v["version"] for v in d["versions"]] == [3, 2, 1]


def test_exclusion_and_maintenance_do_not_falsify_health(client, instance):
    _seed(instance)
    login(client, "it_manager")
    now = utcnow()
    w = client.post("/api/maintenance-windows", json={"name": "patching", "scope_type": "instance", "scope_refs": [str(instance)],
                                                      "starts_at": (now - timedelta(minutes=5)).isoformat(),
                                                      "ends_at": (now + timedelta(hours=1)).isoformat()})
    assert w.status_code == 200
    collect(instance, "volumes")
    items = client.get("/api/daily/checks").json()["items"]
    vol = [i for i in items if i["check_key"] == "fake.volume.free_space"][0]
    assert vol["state"] == "critical" and vol["in_maintenance"] is True  # shown, not hidden
    rec = client.get("/api/records?kind=volume").json()["items"][0]
    assert client.post("/api/exclusions", json={"kind": "test_system", "source_record_id": rec["id"], "reason": "x",
                                                "owner_name": ""}).status_code == 422
    assert client.post("/api/exclusions", json={"kind": "test_system", "source_record_id": rec["id"],
                                                "reason": "lab volume", "owner_name": "Ops"}).status_code == 200
    collect(instance, "volumes")
    vol = [i for i in client.get("/api/daily/checks").json()["items"] if i["check_key"] == "fake.volume.free_space"][0]
    assert vol["excluded"] == 1 and vol["state"] == "not_applicable"
    a = [x for x in client.get("/api/assurance").json()["items"] if x["category"] == "volumes"][0]
    assert a["excluded_count"] == 1 and a["evaluated_count"] == 0  # exclusion visible in assurance


def test_evidence_requires_auditor_or_above(client, instance):
    _seed(instance)
    from app.models import AssuranceResult, CollectionRun
    with session_scope() as s:
        a_id = s.execute(select(AssuranceResult.id)).scalars().first()
        run_id = s.execute(select(CollectionRun.id)).scalars().first()
    login(client, "viewer")
    assert client.get("/api/assurance").status_code == 200  # summary is visible
    assert client.get(f"/api/assurance/{a_id}").status_code == 403
    assert client.get(f"/api/runs/{run_id}").status_code == 403
    login(client, "auditor")
    assert client.get(f"/api/assurance/{a_id}").status_code == 200
    assert client.get("/api/audit").status_code == 200
    assert client.post("/api/daily/review/start").status_code == 403  # read-only role


def test_session_expiry_logout_and_open_redirect(client, monkeypatch):
    from app.core import security
    login(client, "engineer")
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    login(client, "engineer")
    import time as _t
    real = _t.time
    monkeypatch.setattr(security.time, "time", lambda: real() + 9 * 3600)  # past the absolute session lifetime
    assert client.get("/api/auth/me").status_code == 401
    monkeypatch.undo()
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "entra_tenant_id", "t")
    monkeypatch.setattr(get_settings(), "entra_client_id", "c")
    for bad in ("https://evil.example/", "//evil.example"):
        security.begin_login(bad)
    import json
    keys = security.rds().keys("opsiq:oidc:*")
    assert keys and all(json.loads(security.rds().get(k))["next"] == "/" for k in keys)


def test_rate_limit(client, monkeypatch):
    from app.core.config import get_settings
    login(client, "viewer")
    monkeypatch.setattr(get_settings(), "api_rate_limit_per_minute", 5)
    codes = [client.get("/api/meta").status_code for _ in range(8)]
    assert codes.count(200) == 5 and codes.count(429) == 3
    assert client.get("/api/auth/me").status_code == 429  # same budget for normal API calls
    assert client.get("/healthz").status_code == 200  # health endpoints are never limited


def test_inactive_user_and_role_change(client):
    admin = login(client, "administrator", "boss@example.test")
    users = admin.get("/api/users").json()
    me = [u for u in users if u["email"] == "boss@example.test"][0]
    assert admin.patch(f"/api/users/{me['id']}", json={"role": "viewer"}).status_code == 400  # cannot demote self
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    with TestClient(create_app()) as other:
        login(other, "engineer", "eng2@example.test")
        eng = [u for u in admin.get("/api/users").json() if u.get("email") == "eng2@example.test"][0]
        assert admin.patch(f"/api/users/{eng['id']}", json={"is_active": False}).status_code == 200
        assert other.get("/api/auth/me").status_code == 401  # disabled accounts lose access immediately
    assert "user.role_change" in [a["action"] for a in admin.get("/api/audit?page_size=50").json()["items"]]


def test_issue_list_shows_last_ninjaone_check_in(client, instance):
    """The NinjaOne last-contact time of the device behind an issue is shown even when the issue
    was raised by another platform."""
    from app.models import SourceRecord
    _seed(instance)
    login(client, "viewer")
    with session_scope() as s:
        issue = s.execute(select(Issue).where(Issue.asset_id.is_not(None))).scalars().first()
        rec = s.get(SourceRecord, issue.source_record_id)
        s.add(SourceRecord(instance_id=rec.instance_id, integration_type="ninjaone", category="devices", kind="device",
                           source_id="nj-1", name=rec.name, asset_type="physical_server", asset_id=issue.asset_id,
                           identifiers={}, attributes={"last_contact_at": "2026-11-20T10:46:33Z"}, content_hash="x"))
        iid = str(issue.id)
    items = {i["id"]: i for i in client.get("/api/issues?state=active&page_size=100").json()["items"]}
    assert items[iid]["ninjaone_last_contact_at"] == "2026-11-20T10:46:33Z"
    assert all(v["ninjaone_last_contact_at"] is None for k, v in items.items() if k != iid)
    first = client.get("/api/issues?state=active&sort=-ninjaone_last_contact_at").json()["items"][0]
    assert first["id"] == iid  # sortable, devices without NinjaOne last


def test_exclude_device_from_check_directly_from_an_issue(client, instance):
    """From the issues list: the device is exempted with a recorded reason, the issue closes at
    once, the next evaluation does not re-raise it, and ending the exclusion brings it back."""
    _seed(instance)
    login(client, "engineer")
    issue = client.get("/api/issues?q=test-vol").json()["items"][0]
    body = {"ids": [issue["id"]], "reason": "Appliance volume, capacity managed by vendor", "owner_name": "Storage team"}
    assert client.post("/api/issues/exclude", json=body).status_code == 403  # engineers cannot create exceptions
    login(client, "it_manager")
    assert client.post("/api/issues/exclude", json={**body, "reason": "x"}).status_code == 422
    r = client.post("/api/issues/exclude", json=body).json()
    assert r == {"done": 1, "skipped": []}
    after = client.get(f"/api/issues/{issue['id']}").json()
    assert after["technical_state"] == "resolved" and after["resolution_method"] == "no_longer_applicable"
    assert "excluded by policy" in after["resolution_note"]
    ex = client.get("/api/exclusions?active=true").json()
    assert len(ex) == 1 and ex[0]["reason"].startswith("Appliance") and ex[0]["owner_name"] == "Storage team"
    assert ex[0]["check_keys"] == ["fake.volume.free_space"]  # limited to the check that raised the issue
    collect(instance, "volumes")  # still 5% free, but exempt
    assert client.get("/api/issues?state=active&q=test-vol").json()["total"] == 0
    assert "exclusion.create" in [a["action"] for a in client.get("/api/audit?page_size=50").json()["items"]]
    assert client.delete(f"/api/exclusions/{ex[0]['id']}").status_code == 200
    collect(instance, "volumes")
    back = client.get("/api/issues?state=active&q=test-vol").json()["items"]
    assert len(back) == 1 and back[0]["id"] == issue["id"] and back[0]["recurrence_count"] == 1


def test_acknowledged_issues_can_be_filtered_out_but_stay_open(client, instance):
    _seed(instance)
    login(client, "engineer")
    all_active = client.get("/api/issues?state=active").json()
    assert all_active["total"] == 2
    iid = all_active["items"][0]["id"]
    client.post(f"/api/issues/{iid}/actions", json={"action": "acknowledge"})
    assert [i["id"] for i in client.get("/api/issues?state=active&acknowledged=true").json()["items"]] == [iid]
    unack = client.get("/api/issues?state=active&acknowledged=false").json()
    assert unack["total"] == 1 and unack["items"][0]["id"] != iid
    assert client.get("/api/issues?state=active").json()["total"] == 2  # still open, still counted
    assert client.get("/api/dashboard/summary").json()["issues"]["critical"] == 2


def test_daily_checks_and_summary_report_which_issues_are_unacknowledged(client, instance):
    """Acknowledging never changes a check's technical result; views get the counts they need to
    leave acknowledged issues out by default."""
    _seed(instance)
    login(client, "engineer")
    row = [i for i in client.get("/api/daily/checks").json()["items"] if i["check_key"] == "fake.volume.free_space"][0]
    assert (row["state"], row["issue_count"], row["unacknowledged_count"]) == ("critical", 1, 1)
    assert client.get("/api/dashboard/summary").json()["issues"]["unacknowledged"] == 2
    client.post(f"/api/issues/{row['issues'][0]['id']}/actions", json={"action": "acknowledge"})
    row = [i for i in client.get("/api/daily/checks").json()["items"] if i["check_key"] == "fake.volume.free_space"][0]
    assert (row["state"], row["issue_count"], row["unacknowledged_count"]) == ("critical", 1, 0)  # still critical
    assert row["issues"][0]["acknowledged"] is True
    sm = client.get("/api/dashboard/summary").json()
    assert sm["issues"]["unacknowledged"] == 1 and sm["issues"]["critical"] == 2 and sm["health"]["state"] == "critical"
    # overview tiles: what still needs attention, with the acknowledged remainder accounted for
    assert sm["issues"]["unack"]["critical"] == 1 and sm["issues"]["unack"]["without_ticket"] == 1
    assert sm["health"]["needing_attention"] == {"critical": 1, "warning": 0, "acknowledged": 1}
    assert sm["health"]["checks"]["critical"] == 2  # technical counts untouched
    m = sm["integration_matrix"][0]
    assert (m["issues_critical"], m["issues_acknowledged"]) == (1, 1)  # integration table: unacknowledged, remainder stated
    assert row["evidence"]["samples"][0]["acknowledged"] is True  # the affected record behind the acknowledged issue
    with session_scope() as s:
        from app.engines import reporting
        snap = reporting.generate_daily_report(s)
        assert sorted(i["acknowledged"] for i in snap.payload["issues"]) == [False, True]


def test_assets_can_be_filtered_to_names_shared_by_more_than_one_asset(client):
    from app.core.db import session_scope
    from app.models import Asset
    from tests.helpers import login
    with session_scope() as s:
        for name, st in (("PH-WDS-01", "active"), ("ph-wds-01.domain.local", "active"), ("PH-WDS-01", "merged"),
                         ("UNIQUE-01", "active"), ("10.0.0.5", "active"), ("10.0.0.6", "active")):
            s.add(Asset(asset_type="virtual_machine", display_name=name, status=st))
    login(client, "engineer")
    names = sorted(i["display_name"] for i in client.get("/api/assets?same_name=true&page_size=50").json()["items"])
    assert names == ["PH-WDS-01", "ph-wds-01.domain.local"]  # merged copies and unique names are left out
    assert client.get("/api/assets?same_name=true&q=unique").json()["total"] == 0
    assert client.get("/api/assets?page_size=50").json()["total"] >= 4


def test_trend_agent_currency_screen_data(client):
    from datetime import timedelta

    from app.core.crypto import encrypt_secrets
    from app.core.db import session_scope, utcnow
    from app.engines import liveness
    from app.models import Asset, IntegrationInstance, SourceRecord
    from tests.helpers import login
    now = utcnow()

    def iso(days):
        return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={}, secrets_encrypted=encrypt_secrets({"api_key": "x"}))
        ninja = IntegrationInstance(type_key="ninjaone", name="Ninja", config={}, secrets_encrypted=encrypt_secrets({"client_secret": "x"}))
        s.add_all([trend, ninja])
        s.flush()

        def ep(n, name, **attrs):
            a = Asset(asset_type="windows_laptop", display_name=name)
            s.add(a)
            s.flush()
            s.add(SourceRecord(instance_id=trend.id, integration_type="trend_vision_one", category="endpoints", kind="endpoint",
                               source_id=f"g{n}", name=name, identifiers={}, content_hash=f"h{n}", first_seen_at=now, last_seen_at=now,
                               asset_id=a.id, asset_type="windows_laptop", attributes=attrs))
            return a
        ep(1, "CURRENT", agent_out_of_date=False, components_out_of_date=False, last_connected_at=iso(0))
        ep(2, "AGENT-OVERDUE", agent_out_of_date=True, agent_out_of_date_since=iso(10), agent_version_status="updateRecommended",
           components_out_of_date=False, last_connected_at=iso(1))
        ep(3, "AGENT-RECENT", agent_out_of_date=True, agent_out_of_date_since=iso(2), components_out_of_date=False, last_connected_at=iso(0))
        ep(4, "COMP-OFFLINE", agent_out_of_date=False, components_out_of_date=True, components_out_of_date_since=iso(9), last_connected_at=iso(9))
        seen = ep(5, "COMP-SEEN-BY-NINJA", agent_out_of_date=False, components_out_of_date=True, components_out_of_date_since=iso(9),
                  last_connected_at=iso(9))
        # Component currency is decided on the spyware / grayware pattern alone. 4 and 5 are three versions
        # behind the newest seen (2.603, 2.604, 2.605) and have been read as behind for nine days.
        for sid, version, behind_since in (("g1", "2.604.00", iso(9)), ("g2", "2.603.00", iso(9)), ("g3", "2.605.00", None),
                                           ("g4", "2.590.00", iso(9)), ("g5", "2.590.00", iso(9))):
            s.add(SourceRecord(instance_id=trend.id, integration_type="trend_vision_one", category="component_versions",
                               kind="endpoint_components", source_id=sid, name=sid, identifiers={}, content_hash="c" + sid,
                               first_seen_at=now, last_seen_at=now,
                               attributes={"behind_since": behind_since, "components": {
                                   "Spyware/Grayware Pattern": {"version": version, "kind": "pattern"},
                                   "Virus Scan Engine": {"version": "22.610", "kind": "engine"}}}))
        s.add(SourceRecord(instance_id=ninja.id, integration_type="ninjaone", category="devices", kind="device", source_id="n5",
                           name="comp-seen-by-ninja", identifiers={}, content_hash="n5", first_seen_at=now, last_seen_at=now,
                           asset_id=seen.id, asset_type="windows_laptop", attributes={"last_contact_at": iso(0)}))
    liveness.reset_cache()
    login(client, "engineer")

    def names(qs=""):
        return sorted(i["name"] for i in client.get("/api/security/trend-agents?page_size=50" + qs).json()["items"])
    assert names() == ["AGENT-OVERDUE", "AGENT-RECENT", "COMP-OFFLINE", "COMP-SEEN-BY-NINJA"]  # only what is out of date
    assert names("&state=all")[2:4] == ["COMP-OFFLINE", "COMP-SEEN-BY-NINJA"] and len(names("&state=all")) == 5
    assert names("&hide_recent=true") == ["AGENT-OVERDUE", "COMP-OFFLINE", "COMP-SEEN-BY-NINJA"]
    assert names("&hide_recent=true&hide_offline=true") == ["AGENT-OVERDUE", "COMP-SEEN-BY-NINJA"]
    body = client.get("/api/security/trend-agents?page_size=50").json()
    by = {i["name"]: i for i in body["items"]}
    assert by["AGENT-OVERDUE"]["agent_verdict"] == "overdue" and by["AGENT-RECENT"]["agent_verdict"] == "recent"
    assert by["COMP-OFFLINE"]["components_verdict"] == "offline" and by["COMP-SEEN-BY-NINJA"]["components_verdict"] == "overdue"
    assert by["COMP-SEEN-BY-NINJA"]["ninjaone_last_contact_at"] and by["AGENT-OVERDUE"]["asset_name"] == "AGENT-OVERDUE"
    assert body["summary"]["agent_overdue"] == 1 and body["summary"]["components_overdue"] == 1
    assert body["summary"]["allowances"]["server"] == {"agent_days": 7, "component_hours": 48, "component_versions_behind": 2,
                                                         "agent_versions_behind": 2, "agent_online_days": 7, "component_online_days": 7}
    # a tab about one thing: listed, and hidden, by the agent alone or by the components alone
    assert names("&focus=agent") == ["AGENT-OVERDUE", "AGENT-RECENT"]
    assert names("&focus=agent&hide_recent=true") == ["AGENT-OVERDUE"]
    assert names("&focus=components") == ["COMP-OFFLINE", "COMP-SEEN-BY-NINJA"]
    assert names("&focus=components&hide_offline=true") == ["COMP-SEEN-BY-NINJA"]
    # how recently a device must have been online is its own setting
    client.headers["X-CSRF-Token"] = client.headers.get("X-CSRF-Token", "")
    login(client, "administrator")
    assert client.put("/api/settings/trend_currency", json={"value": {"workstation": {"component_online_days": 30, "agent_online_days": 2},
                                                                      "server": {"component_online_days": 30}}}).status_code == 200
    assert names("&focus=components&hide_offline=true") == ["COMP-OFFLINE", "COMP-SEEN-BY-NINJA"]  # 9 days ago now counts as online
    saved = client.get("/api/settings").json()["trend_currency"]["value"]["workstation"]
    assert (saved["agent_online_days"], saved["component_online_days"]) == (2, 30)  # separate windows for agent and components
    # a single value saved by the earlier release still applies to both
    with session_scope() as s:
        from app.models import SystemSetting
        s.merge(SystemSetting(key="trend_currency", value={"workstation": {"online_days": 21}}))
    legacy = client.get("/api/settings").json()["trend_currency"]["value"]["workstation"]
    assert (legacy["agent_online_days"], legacy["component_online_days"]) == (21, 21)
    # a save changes only what it names: an empty one changes nothing, the defaults are restored by sending them
    assert client.put("/api/settings/trend_currency", json={"value": {}}).status_code == 200
    assert client.get("/api/settings").json()["trend_currency"]["value"]["workstation"]["agent_online_days"] == 21
    from app.engines.currency import DEFAULTS as default_allowances
    assert client.put("/api/settings/trend_currency", json={"value": default_allowances}).status_code == 200
    login(client, "engineer")

    # tolerances are changed in the app, separately for servers and workstations
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.integration_type == "trend_vision_one"):
            r.attributes = {**r.attributes, "endpoint_class": "server" if r.name == "AGENT-OVERDUE" else "workstation"}
    assert names("&endpoint_class=server") == ["AGENT-OVERDUE"] and "AGENT-OVERDUE" not in names("&endpoint_class=workstation")
    login(client, "administrator")
    bad = client.put("/api/settings/trend_currency", json={"value": {"server": {"agent_days": -1}}})
    assert bad.status_code == 400 and "server agent days" in bad.json()["detail"]
    ok = client.put("/api/settings/trend_currency",
                    json={"value": {"server": {"agent_days": 14, "component_hours": 24}, "workstation": {"agent_days": 1, "component_hours": 48}}})
    assert ok.status_code == 200
    assert client.get("/api/settings").json()["trend_currency"]["value"]["server"]["agent_days"] == 14
    by = {i["name"]: i for i in client.get("/api/security/trend-agents?page_size=50").json()["items"]}
    assert by["AGENT-OVERDUE"]["agent_verdict"] == "recent"   # a server 10 days out of date is now inside its 14 days
    assert by["AGENT-RECENT"]["agent_verdict"] == "overdue"   # a workstation 2 days out of date is past its 1 day
    assert by["AGENT-OVERDUE"]["agent_allowance_days"] == 14 and by["AGENT-RECENT"]["agent_allowance_days"] == 1

    # installed versions against the "latest" an administrator enters
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint"):
            r.attributes = {**r.attributes, "agent_version": "14.0.0.12000"}
    # the agent's "latest" is derived from the devices Trend itself reports as up to date; a component's is the
    # newest version seen on any device, whatever Trend says about that device overall...
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint"):
            up = r.name == "AGENT-RECENT"  # g3: the one device Trend calls up to date
            r.attributes = {**r.attributes, "agent_version": "14.0.0.12500" if up else "14.0.0.12000",
                            "agent_version_status": "latestVersion" if up else "updateRecommended",
                            "component_version": "latestVersion" if up else "outdatedVersion", "components_out_of_date": not up,
                            "endpoint_class": "workstation"}
    comps = client.get("/api/security/trend-components").json()
    assert [c["name"] for c in comps["items"]] == ["Spyware/Grayware Pattern"]  # only what is monitored is listed
    spy = comps["items"][0]
    assert (spy["latest_seen"], spy["latest_source"], spy["devices"], spy["behind"]) == ("2.605.00", "seen", 5, 4)
    assert comps["agent"]["workstation"] == {"version": "14.0.0.12500", "source": "derived", "derived": "14.0.0.12500"}
    by = {i["name"]: i for i in client.get("/api/security/trend-agents?page_size=50&state=all").json()["items"]}
    over = by["AGENT-OVERDUE"]
    assert over["agent_latest_entered"] == "14.0.0.12500" and over["agent_latest_source"] == "derived" and over["agent_behind_entered"] is True
    # two versions behind the newest: inside the default N-2 allowance, so not counted as behind...
    assert over["components_behind"] == 0 and over["component_versions_allowed_behind"] == 2
    assert {c["name"]: (c["version"], c["latest"], c["releases_behind"], c["behind"]) for c in over["tracked_components"]} == {
        "Spyware/Grayware Pattern": ("2.603.00", "2.605.00", 2, False)}
    # ...until the allowance is tightened to "must be on the latest"
    assert client.put("/api/settings/trend_currency", json={"value": {
        "server": {"agent_days": 14, "component_hours": 24, "component_versions_behind": 0},
        "workstation": {"agent_days": 1, "component_hours": 48, "component_versions_behind": 0}}}).status_code == 200
    by = {i["name"]: i for i in client.get("/api/security/trend-agents?page_size=50&state=all").json()["items"]}
    over = by["AGENT-OVERDUE"]
    assert over["components_behind"] == 1 and by["AGENT-RECENT"]["components_behind"] == 0
    assert by["CURRENT"]["component_versions_known"] is True and by["CURRENT"]["components_behind"] == 1

    # ...and a version entered by an administrator overrides the worked-out one
    assert client.put("/api/settings/trend_reference_versions", json={"value": {"agent": {"server": "nonsense"}}}).status_code == 400
    assert client.put("/api/settings/trend_reference_versions", json={"value": {
        "agent": {"workstation": "14.0.0.12000"}, "components": {"Spyware/Grayware Pattern": "2.603.00", "Virus Scan Engine": ""}}}).status_code == 200
    over = client.get("/api/security/trend-agents?page_size=50&state=all&q=AGENT-OVERDUE").json()["items"][0]
    assert over["agent_latest_source"] == "entered" and over["agent_behind_entered"] is False and over["components_behind"] == 0
    spy = client.get("/api/security/trend-components").json()["items"][0]
    assert spy["latest_entered"] == "2.603.00" and spy["latest_seen"] == "2.605.00" and spy["latest_source"] == "entered"

    # Seen live: Trend said "latest version" for an agent on 202610 while 202612 was on offer, and the screen
    # showed that as behind with "0 releases behind". Monthly releases are now counted from the installed
    # version against what Trend offers, with an N-x allowance like the components.
    assert client.put("/api/settings/trend_reference_versions", json={"value": {
        "agent": {"workstation": ""}, "components": {"Spyware/Grayware Pattern": ""}}}).status_code == 200  # "" clears an entry
    assert client.get("/api/settings").json()["trend_reference_versions"]["value"] == {"agent": {"server": "", "workstation": ""}, "components": {}}
    assert client.put("/api/settings/trend_currency", json={"value": default_allowances}).status_code == 200
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint"):
            v = {"AGENT-OVERDUE": "202610", "AGENT-RECENT": "202609"}.get(r.name, "202612")
            r.attributes = {**r.attributes, "agent_version": v, "agent_release": "n", "agent_release_latest": "202612",
                            "agent_releases_behind": 0}
    by = {i["name"]: i for i in client.get("/api/security/trend-agents?page_size=50&state=all").json()["items"]}
    two, three = by["AGENT-OVERDUE"], by["AGENT-RECENT"]
    assert (two["agent_latest_entered"], two["agent_latest_source"], two["agent_releases_behind"], two["agent_behind_entered"]) == \
        ("202612", "offered", 2, False)   # two releases behind: inside N-2
    assert (three["agent_releases_behind"], three["agent_behind_entered"]) == (3, True)
    assert by["CURRENT"]["agent_releases_behind"] == 0 and by["CURRENT"]["agent_behind_entered"] is False

    # Seen live: an agent 17 releases behind shown as "within allowance" because S.A.M. had only first seen it
    # out of date six days earlier. The version gap is evidence in itself and overrides the first-seen date.
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint", SourceRecord.name == "AGENT-RECENT"):
            r.attributes = {**r.attributes, "agent_version": "202507", "agent_out_of_date": True,
                            "agent_version_status": "updateRecommended",
                            "agent_out_of_date_since": (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    row = client.get("/api/security/trend-agents?page_size=50&state=all&q=AGENT-RECENT").json()["items"][0]
    assert row["agent_releases_behind"] == 17 and row["agent_verdict"] == "overdue"

    # tick boxes that narrow the list to one kind of problem (any of the ticked ones)
    def only(qs):
        return sorted(i["name"] for i in client.get("/api/security/trend-agents?page_size=50&state=all" + qs).json()["items"])
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint", SourceRecord.name == "CURRENT"):
            r.attributes = {**r.attributes, "agent_version_status": "agentEndOfLife"}
    assert only("&agent_problem=true") == ["AGENT-OVERDUE", "AGENT-RECENT"]  # past its days / 17 releases behind
    assert only("&agent_eol=true") == ["CURRENT"]
    assert "COMP-SEEN-BY-NINJA" in only("&components_problem=true") and "AGENT-RECENT" not in only("&components_problem=true")
    assert set(only("&agent_problem=true&agent_eol=true")) == {"AGENT-OVERDUE", "AGENT-RECENT", "CURRENT"}
    row = client.get("/api/security/trend-agents?page_size=50&state=all&q=AGENT-RECENT").json()["items"][0]
    assert row["agent_problem"] is True and row["components_problem"] is False and row["agent_eol"] is False

    # VDI desktops are exempt from Trend's checks, so they are not on this screen either
    assert client.put("/api/settings/vdi", json={"value": {"name_prefixes": ["AGENT-REC"], "purge_superseded_after_days": 7}}).status_code == 200
    body = client.get("/api/security/trend-agents?page_size=50&state=all").json()
    assert "AGENT-RECENT" not in {i["name"] for i in body["items"]} and body["summary"]["vdi_excluded"] == 1

    # ...nor in the tile counts
    all_ = client.get("/api/records/breakdown?field=endpoint_class&integration_type=trend_vision_one&kind=endpoint").json()["total"]
    no_vdi = client.get("/api/records/breakdown?field=endpoint_class&integration_type=trend_vision_one&kind=endpoint&exclude_vdi=true").json()["total"]
    assert (all_, no_vdi) == (5, 4)

    # devices an engineer exempted from the agent check are not on the agent tab (but stay on the components tab)
    from app.models import Exclusion
    with session_scope() as s:
        rec = s.query(SourceRecord).filter(SourceRecord.kind == "endpoint", SourceRecord.name == "AGENT-OVERDUE").one()
        s.add(Exclusion(kind="custom", reason="vendor appliance", owner_name="test", asset_id=rec.asset_id,
                        check_keys=["trend_vision_one.endpoint.agent_version_status"]))
    agent_tab = client.get("/api/security/trend-agents?page_size=50&state=all&focus=agent").json()
    assert "AGENT-OVERDUE" not in {i["name"] for i in agent_tab["items"]} and agent_tab["summary"]["exempt_excluded"] == 1
    assert "AGENT-OVERDUE" in {i["name"] for i in client.get("/api/security/trend-agents?page_size=50&state=all&focus=components").json()["items"]}

    # the raw endpoint list can leave VDI out too, and a "0.0.0.0" agent version is unknown - not out of date
    assert client.get("/api/records?integration_type=trend_vision_one&kind=endpoint&exclude_vdi=true").json()["total"] == 4
    assert client.get("/api/records?integration_type=trend_vision_one&kind=endpoint").json()["total"] == 5
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint", SourceRecord.name == "COMP-OFFLINE"):
            r.attributes = {**r.attributes, "agent_version": "0.0.0.0", "agent_out_of_date": None, "agent_version_status": "unknownVersions",
                            "agent_release_latest": "202612"}
    agents = client.get("/api/security/trend-agents?page_size=50&focus=agent").json()["items"]
    assert "COMP-OFFLINE" not in {i["name"] for i in agents}  # nothing known about its agent: not on the out-of-date list
    row = client.get("/api/security/trend-agents?page_size=50&state=all&focus=agent&q=COMP-OFFLINE").json()["items"][0]
    assert row["agent_behind_entered"] is None and row["agent_verdict"] == "unknown"

    # Trend's own verdict governs the agent. For the components it now decides nothing: a device Trend calls up
    # to date whose spyware pattern is behind the newest is listed, on the strength of that pattern alone.
    client.put("/api/settings/trend_currency", json={"value": {"server": {"component_versions_behind": 0},
                                                              "workstation": {"component_versions_behind": 0}}})
    client.put("/api/settings/vdi", json={"value": {"name_prefixes": [], "purge_superseded_after_days": 7}})
    with session_scope() as s:
        for r in s.query(SourceRecord).filter(SourceRecord.kind == "endpoint", SourceRecord.name.in_(["AGENT-OVERDUE", "AGENT-RECENT"])):
            newest = r.name == "AGENT-RECENT"
            r.attributes = {**r.attributes, "component_version": "latestVersion", "components_out_of_date": False,
                            "agent_version": "202612" if newest else "202609", "agent_out_of_date": False,
                            "agent_version_status": "latestVersion", "agent_release_latest": "202612"}
    row = client.get("/api/security/trend-agents?page_size=50&state=all&q=AGENT-OVERDUE").json()["items"][0]
    assert row["components_verdict"] == "overdue" and row["components_behind"] == 1 and row["components_problem"] is True
    assert row["component_version"] == "latestVersion" and [c["behind"] for c in row["tracked_components"]] == [True]
    assert row["agent_releases_behind"] == 3 and row["agent_behind_entered"] is False and row["agent_problem"] is False
    assert "AGENT-OVERDUE" in {i["name"] for i in client.get("/api/security/trend-agents?page_size=50&focus=components").json()["items"]}
    assert "AGENT-OVERDUE" not in {i["name"] for i in client.get("/api/security/trend-agents?page_size=50&focus=agent").json()["items"]}
