"""Time-limited exemptions for specific endpoints, added from the Endpoint Protection screens."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.core.db import session_scope, utcnow
from app.engines import exemptions
from app.engines.checks import ExclusionIndex
from app.models import AuditLog, CheckDefinition, Exclusion, IntegrationInstance, Issue, SourceRecord
from tests.helpers import login

URL = "/api/security/trend-agents"


def _estate() -> dict[str, int]:
    """Three Trend endpoints and a NinjaOne device; an open pattern issue on the first endpoint."""
    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={"region": "eu"})
        ninja = IntegrationInstance(type_key="ninjaone", name="NinjaOne", config={"client_id": "x"})
        s.add_all([trend, ninja])
        s.flush()
        ids = {}
        for n, name in enumerate(("ZT0001", "ZT0002", "HQ-APP-01")):
            r = SourceRecord(instance_id=trend.id, integration_type="trend_vision_one", category="endpoints", kind="endpoint",
                             source_id=f"guid-{n}", name=name, asset_type="windows_laptop", content_hash="x",
                             attributes={"endpoint_class": "server" if name.startswith("HQ") else "workstation"})
            s.add(r)
            s.flush()
            ids[name] = r.id
        other = SourceRecord(instance_id=ninja.id, integration_type="ninjaone", category="devices", kind="device", source_id="9",
                             name="ZT0001", asset_type="windows_laptop", content_hash="x")
        s.add(other)
        s.flush()
        ids["ninja"] = other.id
        check = s.execute(select(CheckDefinition).where(CheckDefinition.key == exemptions.COMPONENT_KEY)).scalar_one()
        s.add(Issue(fingerprint="f1", check_id=check.id, origin="opsiq", integration_type="trend_vision_one", instance_id=trend.id,
                    source_record_id=ids["ZT0001"], title="Spyware/grayware pattern on ZT0001 is out of date", severity="warning",
                    technical_state="open", workflow_state="new", first_detected_at=utcnow(), last_detected_at=utcnow(),
                    opened_at=utcnow()))
        return ids


def _names(client, **params) -> list[str]:
    r = client.get(URL, params={"state": "all", "page_size": 200, **params})
    assert r.status_code == 200, r.text
    return sorted(i["name"] for i in r.json()["items"])


def test_an_endpoint_is_exempt_from_the_check_it_was_exempted_from_until_the_date_given(client):
    login(client)
    ids = _estate()
    assert _names(client, focus="components") == ["HQ-APP-01", "ZT0001", "ZT0002"]
    until = utcnow() + timedelta(days=14)
    r = client.post("/api/exemptions", json={"scopes": ["trend_components"], "record_ids": [ids["ZT0001"], ids["HQ-APP-01"]],
                                             "reason": "Away on long-term leave", "expires_at": until.isoformat()})
    assert r.status_code == 200, r.text
    assert (r.json()["created"], r.json()["issues_closed"], r.json()["check_keys"]) == (2, 1, [exemptions.COMPONENT_KEY])
    # left out of the pattern list - and only that one: the agent list still has them
    assert _names(client, focus="components") == ["ZT0002"]
    assert _names(client, focus="agent") == ["HQ-APP-01", "ZT0001", "ZT0002"]
    body = client.get(URL, params={"focus": "components", "state": "all"}).json()
    assert body["summary"]["exempt_excluded"] == 2 and body["items"][0]["exempt"] is False
    # ...and listed on request, with who, why and until when
    shown = client.get(URL, params={"focus": "components", "state": "exempt"}).json()["items"]
    assert sorted(i["name"] for i in shown) == ["HQ-APP-01", "ZT0001"]
    one = next(i for i in shown if i["name"] == "ZT0001")
    assert one["exempt"] and one["exempt_reason"] == "Away on long-term leave" and one["exempt_device_only"] is True
    assert one["exempt_until"].startswith(until.isoformat()[:16]) and one["exempt_by"]
    assert client.get(URL, params={"focus": "agent", "state": "exempt"}).json()["items"] == []
    with session_scope() as s:
        # the issue it had open closed at once as excluded by policy, and the check itself now leaves it out
        issue = s.execute(select(Issue)).scalar_one()
        assert issue.technical_state == "resolved" and issue.resolution_method == "no_longer_applicable"
        assert issue.resolution_note == "excluded by policy (other): Away on long-term leave"
        rec = s.get(SourceRecord, ids["ZT0001"])
        assert ExclusionIndex(s, utcnow()).match(rec, exemptions.COMPONENT_KEY) is not None
        assert ExclusionIndex(s, utcnow()).match(rec, exemptions.AGENT_KEY) is None
        assert ExclusionIndex(s, utcnow()).match(rec, "trend_vision_one.endpoint.sensor_connectivity") is None
        # it ends on its date: from then on the check sees the endpoint again
        assert ExclusionIndex(s, until + timedelta(minutes=1)).match(rec, exemptions.COMPONENT_KEY) is None
        made = s.execute(select(AuditLog).where(AuditLog.action == "exclusion.create")).scalars().all()
        assert sorted(a.after["device"] for a in made) == ["HQ-APP-01", "ZT0001"]
    # the date has passed: listed again, with nothing left under "exempt"
    with session_scope() as s:
        for ex in s.execute(select(Exclusion)).scalars():
            ex.expires_at = utcnow() - timedelta(minutes=1)
    assert _names(client, focus="components") == ["HQ-APP-01", "ZT0001", "ZT0002"]
    assert client.get(URL, params={"focus": "components", "state": "exempt"}).json()["items"] == []


def test_both_checks_at_once_a_newer_exemption_replaces_the_older_and_one_can_be_ended_early(client):
    login(client)
    ids = _estate()
    soon, later = (utcnow() + timedelta(days=d) for d in (7, 60))
    first = client.post("/api/exemptions", json={"scopes": ["trend_agent", "trend_components"], "record_ids": [ids["ZT0002"]],
                                                 "reason": "Being rebuilt", "expires_at": soon.isoformat()})
    assert first.status_code == 200 and first.json()["check_keys"] == [exemptions.AGENT_KEY, exemptions.COMPONENT_KEY]
    assert _names(client, focus="agent") == _names(client, focus="components") == ["HQ-APP-01", "ZT0001"]
    assert _names(client) == ["HQ-APP-01", "ZT0001"]  # the combined list leaves out what is exempt from both
    # extended: one exemption in force for the device, with the new date
    again = client.post("/api/exemptions", json={"scopes": ["trend_agent", "trend_components"], "record_ids": [ids["ZT0002"]],
                                                 "reason": "Rebuild delayed", "expires_at": later.isoformat()})
    assert again.status_code == 200 and again.json()["replaced"] == 1
    shown = client.get(URL, params={"focus": "agent", "state": "exempt"}).json()["items"]
    assert [(i["name"], i["exempt_reason"]) for i in shown] == [("ZT0002", "Rebuild delayed")]
    with session_scope() as s:
        assert sorted(e.active for e in s.execute(select(Exclusion)).scalars()) == [False, True]
    # ended early from the row
    assert client.delete(f"/api/exclusions/{shown[0]['exemption_id']}").status_code == 200
    assert _names(client, focus="agent") == ["HQ-APP-01", "ZT0001", "ZT0002"]


def test_an_exemption_must_be_temporary_explained_and_for_a_device_the_list_is_about(client):
    login(client)
    ids = _estate()
    ok = {"scopes": ["trend_components"], "record_ids": [ids["ZT0001"]], "reason": "Awaiting repair",
          "expires_at": (utcnow() + timedelta(days=30)).isoformat()}
    for change, status, said in (
            ({"expires_at": (utcnow() - timedelta(hours=1)).isoformat()}, 400, "in the future"),
            ({"expires_at": (utcnow() + timedelta(days=500)).isoformat()}, 400, "a year at most"),
            ({"scopes": ["everything"]}, 400, "unknown exemption scope"),
            ({"record_ids": [ids["ninja"]]}, 400, "cannot be exempted"),           # not a Trend endpoint
            ({"record_ids": [ids["ZT0001"], 999999]}, 400, "cannot be exempted"),  # all or nothing
            ({"scopes": ["trend_components", "asset_comparison"]}, 400, "cannot be exempted"),
            ({"reason": "x"}, 422, ""), ({"record_ids": []}, 422, "")):
        r = client.post("/api/exemptions", json={**ok, **change})
        assert r.status_code == status and said in str(r.json()["detail"]), r.text
    with session_scope() as s:
        assert s.execute(select(Exclusion)).first() is None  # nothing was made by any of those
    for role in ("engineer", "viewer"):  # as for every other exclusion: a manager's decision
        login(client, role=role)
        assert client.post("/api/exemptions", json=ok).status_code == 403
    login(client, role="it_manager")
    assert client.post("/api/exemptions", json=ok).status_code == 200


def test_every_individually_set_exemption_is_listed_in_one_place_whatever_it_was_made_for(client):
    from app.models import Asset
    login(client)
    ids = _estate()
    with session_scope() as s:
        asset = Asset(asset_type="physical_server", display_name="HQ-FILE-01")
        s.add(asset)
        s.flush()
        asset_id = str(asset.id)
    soon, later = (utcnow() + timedelta(days=d) for d in (5, 90))
    # from the Endpoint Protection screen, for two checks ...
    assert client.post("/api/exemptions", json={"scopes": ["trend_agent", "trend_components"], "record_ids": [ids["ZT0001"]],
                                                "reason": "Being rebuilt", "expires_at": soon.isoformat()}).status_code == 200
    assert client.post("/api/exemptions", json={"scopes": ["trend_components"], "record_ids": [ids["ZT0002"]],
                                                "reason": "On long-term leave", "expires_at": later.isoformat()}).status_code == 200
    # ... under Policies for a whole device with no end date, and by name pattern (which is not "individual")
    assert client.post("/api/exclusions", json={"kind": "retired", "asset_id": asset_id, "reason": "Decommissioned", "owner_name": "IT"}).status_code == 200
    assert client.post("/api/exclusions", json={"kind": "test_system", "name_pattern": "lab-*", "reason": "Lab", "owner_name": "IT"}).status_code == 200
    in_force = {"status": "active", "covers": "device"}  # what the Exemptions page opens on
    body = client.get("/api/exemptions", params={"sort": "name", **in_force}).json()
    got = [(i["device"], i["exempt_from"], i["status"], i["expires_at"] is not None) for i in body["items"]]
    assert got == [
        ("HQ-FILE-01", ["Every check (retired)"], "active", False),
        ("ZT0001", ["Security agent out of date beyond its allowance", "Spyware/grayware pattern out of date beyond its allowance"], "active", True),
        ("ZT0002", ["Spyware/grayware pattern out of date beyond its allowance"], "active", True),
    ]
    summary = body["summary"]
    assert (summary["active"], summary["ending_soon"], summary["by_pattern"]) == (3, 1, 1)
    # what there is to filter by: each thing the listed exemptions are exempt from, with how many
    agent, pattern = "Security agent out of date beyond its allowance", "Spyware/grayware pattern out of date beyond its allowance"
    assert summary["exempt_from_options"] == [
        {"value": "kind:retired", "label": "Every check (retired)", "count": 1},
        {"value": exemptions.AGENT_KEY, "label": agent, "count": 1},
        {"value": exemptions.COMPONENT_KEY, "label": pattern, "count": 2},  # an exemption from two checks counts under both
    ]
    one = next(i for i in body["items"] if i["device"] == "ZT0001")
    assert one["ending_soon"] and 4 < one["days_left"] <= 5 and one["reason"] == "Being rebuilt" and one["added_by"] and one["source"] == "Trend"
    assert one["source_record_id"] == ids["ZT0001"] and one["covers"] == "device"

    def devices(**params) -> list[str]:
        r = client.get("/api/exemptions", params={"sort": "name", **in_force, **params})
        assert r.status_code == 200, r.text
        return [i["device"] for i in r.json()["items"]]
    assert devices(status="ending") == ["ZT0001"]  # ending within a fortnight
    assert devices(covers="pattern") == ["lab-*"] and devices(covers="") == ["HQ-FILE-01", "lab-*", "ZT0001", "ZT0002"]
    assert devices(q="leave") == ["ZT0002"] and devices(q="retired") == ["HQ-FILE-01"]
    assert devices(check_key=exemptions.AGENT_KEY) == ["ZT0001"]
    assert devices(exempt_from=exemptions.COMPONENT_KEY) == ["ZT0001", "ZT0002"]
    assert devices(exempt_from=f"{exemptions.AGENT_KEY},kind:retired") == ["HQ-FILE-01", "ZT0001"]  # any of them
    assert devices(exempt_from="kind:retired", q="zt") == [] and devices(exempt_from="no.such.check") == []
    # the choices follow the other filters, not the choice itself: picking one does not hide the rest
    picked = client.get("/api/exemptions", params={**in_force, "exempt_from": exemptions.AGENT_KEY}).json()
    assert picked["total"] == 1 and len(picked["summary"]["exempt_from_options"]) == 3
    by_pattern = client.get("/api/exemptions", params={"status": "active", "covers": "pattern"}).json()["summary"]["exempt_from_options"]
    assert by_pattern == [{"value": "kind:test_system", "label": "Every check (test system)", "count": 1}]
    assert [o["count"] for o in client.get("/api/exemptions", params={**in_force, "q": "leave"}).json()["summary"]["exempt_from_options"]] == [1]
    # nothing chosen at all: every exemption, in force or not, for one device or by pattern
    assert client.get("/api/exemptions").json()["total"] == 4
    assert devices(sort="-expires_at")[:2] == ["ZT0002", "ZT0001"]  # one with no end date sorts last either way
    # ended and expired ones leave the list of those in force, and are kept under "past"
    assert client.delete(f"/api/exclusions/{one['id']}").status_code == 200
    with session_scope() as s:
        ex = s.execute(select(Exclusion).where(Exclusion.source_record_id == ids["ZT0002"])).scalar_one()
        ex.expires_at = utcnow() - timedelta(hours=1)
    assert devices() == ["HQ-FILE-01"]
    past = client.get("/api/exemptions", params={"status": "past", "sort": "name"}).json()["items"]
    assert [(i["device"], i["status"]) for i in past] == [("ZT0001", "ended"), ("ZT0002", "expired")]
    assert client.get("/api/exemptions", params={"status": "nonsense"}).status_code == 400
    assert client.get("/api/exemptions", params={"format": "csv", "status": ""}).text.splitlines()[0].startswith("device,covers,source,exempt_from_text")
    login(client, role="viewer")  # anyone who can read S.A.M. can see what is exempt
    assert client.get("/api/exemptions").status_code == 200
