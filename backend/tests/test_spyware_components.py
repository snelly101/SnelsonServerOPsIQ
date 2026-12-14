"""Trend component currency is decided on the monitored components alone - spyware / grayware unless the
integration names others. Trend's overall "components outdated" status and every other pattern or engine
play no part. Synthetic data only."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select

from app.core.crypto import encrypt_secrets
from app.core.db import session_scope, utcnow
from app.engines import checks, liveness
from app.models import (
    Asset,
    CheckDefinition,
    CollectionRun,
    Exclusion,
    IntegrationInstance,
    SourceRecord,
    SystemSetting,
)
from tests.helpers import login

CHECK = "trend_vision_one.endpoint.component_version"
SPYWARE = "Spyware/Grayware Pattern"
BOTH_HIDDEN = "&hide_recent=true&hide_offline=true"


def _ago(**kw: float) -> str:
    return (utcnow() - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _trend(**config: Any) -> Any:
    now = utcnow()
    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config=config, secrets_encrypted=encrypt_secrets({"api_key": "x"}))
        s.add(trend)
        s.flush()
        for cat in ("endpoints", "component_versions"):
            s.add(CollectionRun(instance_id=trend.id, category=cat, status="success", stage="complete", started_at=now, finished_at=now,
                                pagination_complete=True))
        return trend.id


def _device(tid: Any, n: int, name: str, spyware: str | None = "2.605.00", *, read: timedelta | None = timedelta(minutes=30),
            behind_for: timedelta | None = None, connected: timedelta = timedelta(minutes=5), trend_says: str = "latestVersion",
            components: dict | None = None, clock: bool = True) -> None:
    """One Trend endpoint and what was last read of its components. ``read`` = how long ago (None: never read).
    ``behind_for`` = for how long it has been read as not on the newest version. ``clock=False``: a reading
    stored by a release that did not record that yet."""
    now = utcnow()
    with session_scope() as s:
        a = Asset(asset_type="physical_server", display_name=name)
        s.add(a)
        s.flush()
        s.add(SourceRecord(
            instance_id=tid, integration_type="trend_vision_one", category="endpoints", kind="endpoint", source_id=f"g{n}", name=name,
            identifiers={}, content_hash=f"h{n}", first_seen_at=now, last_seen_at=now, asset_id=a.id, asset_type="physical_server",
            attributes={"endpoint_class": "server", "last_connected_at": (now - connected).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "agent_out_of_date": False, "agent_version_status": "latestVersion",
                        # Trend's own overall verdict on the components - stored, shown, and decisive for nothing
                        "component_version": trend_says, "components_out_of_date": trend_says == "outdatedVersion",
                        "components_out_of_date_since": _ago(days=30) if trend_says == "outdatedVersion" else None}))
        if read is not None:
            comps = components if components is not None else {SPYWARE: {"version": spyware, "updated_at": _ago(days=1), "kind": "pattern"}}
            attrs: dict[str, Any] = {"components": comps, "component_count": len(comps)}
            if clock:
                attrs["behind_since"] = (now - behind_for).strftime("%Y-%m-%dT%H:%M:%SZ") if behind_for is not None else None
            s.add(SourceRecord(instance_id=tid, integration_type="trend_vision_one", category="component_versions", kind="endpoint_components",
                               source_id=f"g{n}", name=name, identifiers={}, content_hash=f"c{n}", first_seen_at=now,
                               last_seen_at=now - read, attributes=attrs))
    liveness.reset_cache()


def _estate(tid: Any) -> None:
    """Three devices on recent versions, so that 2.590.00 is three versions behind the newest."""
    _device(tid, 1, "NEWEST", "2.605.00")
    _device(tid, 2, "ONE-BEHIND", "2.604.00", behind_for=timedelta(days=9))
    _device(tid, 3, "TWO-BEHIND", "2.603.00", behind_for=timedelta(days=9))


def _check(tid: Any) -> dict:
    """What the check reports, by device name."""
    with session_scope() as s:
        chk = s.execute(select(CheckDefinition).where(CheckDefinition.key == CHECK)).scalar_one()
        ev = checks.evaluate_check(s, chk, s.get(IntegrationInstance, tid), utcnow())
        names = {r.id: r.name for r in s.execute(select(SourceRecord)).scalars()}
        return {"state": ev.state, "findings": sorted(f.record.name for f in ev.findings),
                "value": {f.record.name: f.value for f in ev.findings},
                "unknown": {names[i]: why for i, why in ev.unknown_ids.items()}, "healthy": sorted(names[i] for i in ev.healthy_ids),
                "cleared": {names[i]: why for i, why in ev.cleared_ids.items()}}


def _tab(client, extra: str = BOTH_HIDDEN) -> list[str]:
    body = client.get(f"/api/security/trend-agents?page_size=100&endpoint_class=server&focus=components{extra}").json()
    return sorted(i["name"] for i in body["items"])


def _row(client, name: str) -> dict:
    return client.get(f"/api/security/trend-agents?page_size=5&state=all&focus=components&q={name}").json()["items"][0]


def test_only_the_spyware_pattern_decides_whatever_trend_says_about_the_components_overall(client, instance):
    """The decision: ignore Trend's overall component status; raise the issue when the spyware / grayware
    pattern is behind the latest for longer than the allowance."""
    tid = _trend()
    _estate(tid)
    # Trend calls this one up to date, but its spyware pattern is three versions behind and has been for days
    _device(tid, 4, "STALE-SPYWARE", "2.590.00", behind_for=timedelta(days=5), trend_says="latestVersion")
    # Trend flags this one as outdated (some other component), and an old release stored that component too
    _device(tid, 5, "FLAGGED-BY-TREND", trend_says="outdatedVersion", components={
        SPYWARE: {"version": "2.605.00", "updated_at": _ago(hours=3), "kind": "pattern"},
        "Virus Pattern": {"version": "1.0", "updated_at": _ago(days=400), "kind": "pattern"}})
    with session_scope() as s:  # ...and a latest version once entered for it is ignored along with it
        s.add(SystemSetting(key="trend_reference_versions", value={"agent": {}, "components": {"Virus Pattern": "99.0"}}))

    got = _check(tid)
    assert got["findings"] == ["STALE-SPYWARE"] and got["state"] == "warning"
    assert got["healthy"] == ["FLAGGED-BY-TREND", "NEWEST", "ONE-BEHIND", "TWO-BEHIND"] and not got["unknown"]
    assert got["value"]["STALE-SPYWARE"] == f"{SPYWARE} 2.590.00 (latest 2.605.00)"  # what the issue shows as its evidence

    login(client, "engineer")
    assert _tab(client) == ["STALE-SPYWARE"]  # the tab and the check use the same rule
    stale, flagged = _row(client, "STALE-SPYWARE"), _row(client, "FLAGGED-BY-TREND")
    assert (stale["components_verdict"], stale["components_behind"], stale["components_problem"]) == ("overdue", 1, True)
    assert stale["components_detail"] == f"{SPYWARE} 2.590.00 (latest 2.605.00): more than 2 versions behind"
    assert stale["component_version"] == "latestVersion"  # Trend's status is still shown, for information
    assert [(c["name"], c["version"], c["latest"], c["source"], c["releases_behind"], c["behind"]) for c in stale["tracked_components"]] == [
        (SPYWARE, "2.590.00", "2.605.00", "seen", 3, True)]
    assert (flagged["components_verdict"], flagged["components_behind"], flagged["components_problem"]) == ("current", 0, False)
    assert [c["name"] for c in flagged["tracked_components"]] == [SPYWARE]  # nothing else is compared, or shown
    assert _row(client, "TWO-BEHIND")["components_verdict"] == "current"  # two versions behind is inside the allowance

    # the settings card lists the monitored components only
    comps = client.get("/api/security/trend-components").json()
    assert [c["name"] for c in comps["items"]] == [SPYWARE] and comps["monitored"] == ["grayware", "greyware", "spyware"]
    assert (comps["items"][0]["latest_seen"], comps["items"][0]["latest_source"], comps["items"][0]["devices"], comps["items"][0]["behind"]) == (
        "2.605.00", "seen", 5, 3)


def test_the_allowance_runs_from_when_the_device_was_first_read_as_behind(client, instance):
    tid = _trend()
    _estate(tid)
    _device(tid, 4, "BEHIND-FOR-DAYS", "2.590.00", behind_for=timedelta(days=5))
    _device(tid, 5, "BEHIND-SINCE-THIS-MORNING", "2.590.00", behind_for=timedelta(hours=10))
    # read before the upgrade: no first-seen time was recorded, so the allowance counts from the reading
    _device(tid, 6, "READ-BEFORE-THE-UPGRADE", "2.590.00", read=timedelta(hours=3), clock=False)
    _device(tid, 7, "READ-LONG-BEFORE-THE-UPGRADE", "2.590.00", read=timedelta(hours=60), clock=False)
    # behind for a month, but it has been switched off for nine days: it could not have updated
    _device(tid, 8, "SWITCHED-OFF", "2.590.00", behind_for=timedelta(days=30), connected=timedelta(days=9))

    got = _check(tid)
    assert got["findings"] == ["BEHIND-FOR-DAYS", "READ-LONG-BEFORE-THE-UPGRADE"]
    assert {"BEHIND-SINCE-THIS-MORNING", "READ-BEFORE-THE-UPGRADE"} <= set(got["healthy"])  # behind, inside the 48 hours
    assert got["cleared"] == {"SWITCHED-OFF": "the device has not been online to update"}

    login(client, "engineer")
    assert _tab(client) == ["BEHIND-FOR-DAYS", "READ-LONG-BEFORE-THE-UPGRADE"]
    assert _tab(client, "&hide_offline=true") == ["BEHIND-FOR-DAYS", "BEHIND-SINCE-THIS-MORNING", "READ-BEFORE-THE-UPGRADE",
                                                  "READ-LONG-BEFORE-THE-UPGRADE"]
    assert _tab(client, "") == ["BEHIND-FOR-DAYS", "BEHIND-SINCE-THIS-MORNING", "READ-BEFORE-THE-UPGRADE", "READ-LONG-BEFORE-THE-UPGRADE",
                                "SWITCHED-OFF"]
    verdicts = {n: _row(client, n)["components_verdict"] for n in ("BEHIND-SINCE-THIS-MORNING", "READ-BEFORE-THE-UPGRADE", "SWITCHED-OFF")}
    assert verdicts == {"BEHIND-SINCE-THIS-MORNING": "recent", "READ-BEFORE-THE-UPGRADE": "recent", "SWITCHED-OFF": "offline"}
    row = _row(client, "BEHIND-FOR-DAYS")
    assert row["components_behind_since"] == _ago(days=5)[:13] + row["components_behind_since"][13:]  # the stored first-seen time
    assert row["components_read_at"] and row["components_updated_at"]

    # the allowance and the number of versions allowed are per device class, in System Settings
    login(client, "administrator")
    assert client.put("/api/settings/trend_currency", json={"value": {"server": {"component_hours": 240}}}).status_code == 200
    assert _check(tid)["findings"] == []  # ten days' grace: five days behind is inside it
    assert client.put("/api/settings/trend_currency", json={"value": {"server": {"component_hours": 48, "component_versions_behind": 0}}}).status_code == 200
    # "must be on the newest": one and two versions behind now count, and both have been behind for nine days
    assert _check(tid)["findings"] == ["BEHIND-FOR-DAYS", "ONE-BEHIND", "READ-LONG-BEFORE-THE-UPGRADE", "TWO-BEHIND"]


def test_what_is_not_known_about_a_device_is_never_reported_as_up_to_date(client, instance):
    tid = _trend()
    _estate(tid)
    _device(tid, 4, "NOT-READ-YET", read=None)
    _device(tid, 5, "NOT-READ-AND-SWITCHED-OFF", read=None, connected=timedelta(days=30))
    _device(tid, 6, "NO-VERSION-REPORTED", None)
    _device(tid, 7, "READ-FIVE-DAYS-AGO", "2.605.00", read=timedelta(days=5))
    _device(tid, 8, "NO-SPYWARE-COMPONENT", components={"Virus Pattern": {"version": "19.801.00", "kind": "pattern"}})
    _device(tid, 9, "MAC-WITH-OTHER-COMPONENTS", components={})   # stored by this release: only the count of the others is kept
    _device(tid, 10, "NO-COMPONENTS-AT-ALL", components={})
    with session_scope() as s:
        for sid, reported in (("g9", 7), ("g10", 0)):
            r = s.execute(select(SourceRecord).where(SourceRecord.kind == "endpoint_components", SourceRecord.source_id == sid)).scalar_one()
            r.attributes = {**r.attributes, "components_reported": reported}

    got = _check(tid)
    assert got["findings"] == [] and got["healthy"] == ["NEWEST", "ONE-BEHIND", "TWO-BEHIND"]
    assert got["unknown"] == {"NOT-READ-YET": "its component versions have not been read yet",
                              "NO-VERSION-REPORTED": f"no version was reported for {SPYWARE}",
                              "READ-FIVE-DAYS-AGO": "its component versions were last read 5 days ago",
                              # no component list at all is missing data; other components but not these is not
                              "NO-COMPONENTS-AT-ALL": "Trend returned no components for this device"}
    assert got["cleared"] == {"NOT-READ-AND-SWITCHED-OFF": "the device has not been online to update",
                              "NO-SPYWARE-COMPONENT": "this device reports no monitored component",
                              "MAC-WITH-OTHER-COMPONENTS": "this device reports no monitored component"}
    assert got["state"] == "unknown"  # the check as a whole cannot be called healthy while devices are unknown

    login(client, "engineer")
    assert _tab(client) == []  # nothing is out of date...
    assert _tab(client, "&state=unknown") == ["NO-COMPONENTS-AT-ALL", "NO-VERSION-REPORTED", "NOT-READ-YET", "READ-FIVE-DAYS-AGO"]  # ...and these are not known
    row = _row(client, "NOT-READ-YET")
    assert (row["components_verdict"], row["component_versions_known"], row["components_behind"], row["tracked_components"]) == (
        "unknown", False, None, [])
    assert _row(client, "NO-VERSION-REPORTED")["components_unknown"] == 1
    assert _row(client, "NO-SPYWARE-COMPONENT")["components_verdict"] == "none"
    assert _row(client, "READ-FIVE-DAYS-AGO")["components_detail"] == "its component versions were last read 5 days ago"


def test_a_setting_that_matches_no_component_makes_every_device_unknown_not_healthy(instance):
    tid = _trend(monitored_components=["no such pattern"])
    _estate(tid)
    got = _check(tid)
    assert got["findings"] == [] and got["healthy"] == [] and got["state"] == "unknown"
    assert set(got["unknown"]) == {"NEWEST", "ONE-BEHIND", "TWO-BEHIND"}
    assert all("check the Trend integration's 'monitored components' setting" in why for why in got["unknown"].values())


def test_the_latest_version_is_the_newest_seen_unless_one_is_entered(client, instance):
    tid = _trend()
    _estate(tid)
    _device(tid, 4, "STALE-SPYWARE", "2.590.00", behind_for=timedelta(days=5))
    assert _check(tid)["findings"] == ["STALE-SPYWARE"]
    login(client, "administrator")

    def enter(version: str) -> None:
        r = client.put("/api/settings/trend_reference_versions", json={"value": {"components": {SPYWARE: version}}})
        assert r.status_code == 200, r.text
    # the newest seen is not yet approved here: 2.603 is entered as the latest, and 2.590 is one version behind it
    enter("2.603.00")
    assert _check(tid)["findings"] == []
    row = _row(client, "STALE-SPYWARE")
    assert [(c["latest"], c["source"], c["releases_behind"]) for c in row["tracked_components"]] == [("2.603.00", "entered", 1)]
    item = client.get("/api/security/trend-components").json()["items"][0]
    assert (item["latest_entered"], item["latest_seen"], item["latest_source"], item["behind"]) == ("2.603.00", "2.605.00", "entered", 1)
    # a version newer than any device has: everything is measured against it
    enter("2.610.00")
    assert _row(client, "NEWEST")["tracked_components"][0]["releases_behind"] == 1
    assert _row(client, "STALE-SPYWARE")["tracked_components"][0]["releases_behind"] == 4
    assert _check(tid)["findings"] == ["STALE-SPYWARE", "TWO-BEHIND"]  # three behind 2.610, and behind for nine days
    enter("")  # cleared: back to the newest seen
    assert _check(tid)["findings"] == ["STALE-SPYWARE"]


def test_which_components_are_monitored_is_the_integrations_setting(client, instance):
    """Records stored by an earlier release hold every component; what is read out of them follows the setting."""
    everything = {SPYWARE: {"version": "2.605.00", "kind": "pattern"}, "Smart Scan Agent Pattern": {"version": "19.801.00", "kind": "pattern"}}
    old_smart = {**everything, "Smart Scan Agent Pattern": {"version": "19.700.00", "kind": "pattern"}}
    for words, expected in ((None, []), (["smart scan"], ["OLD-SMART-SCAN"]), ([], ["OLD-SMART-SCAN"]), (["spyware"], [])):
        with session_scope() as s:
            for model in (SourceRecord, CollectionRun, IntegrationInstance):
                for row in s.execute(select(model)).scalars():
                    if getattr(row, "type_key", "trend_vision_one") == "trend_vision_one" or model is not IntegrationInstance:
                        s.delete(row)
        tid = _trend(**({} if words is None else {"monitored_components": words}))
        _device(tid, 1, "NEWEST", components=everything)
        _device(tid, 2, "OLD-SMART-SCAN", components=old_smart, behind_for=timedelta(days=5))
        with session_scope() as s:
            s.merge(SystemSetting(key="trend_currency", value={"server": {"component_versions_behind": 0}}))
        assert _check(tid)["findings"] == expected, words
    login(client, "engineer")
    assert [c["name"] for c in _row(client, "OLD-SMART-SCAN")["tracked_components"]] == [SPYWARE]


def test_a_device_exempted_from_the_check_is_on_neither_the_tab_nor_the_findings(client, instance):
    tid = _trend()
    _estate(tid)
    _device(tid, 4, "STALE-SPYWARE", "2.590.00", behind_for=timedelta(days=5))
    _device(tid, 5, "STALE-APPLIANCE", "2.590.00", behind_for=timedelta(days=5))
    with session_scope() as s:
        rec = s.execute(select(SourceRecord).where(SourceRecord.kind == "endpoint", SourceRecord.name == "STALE-APPLIANCE")).scalar_one()
        s.add(Exclusion(kind="custom", reason="vendor appliance", owner_name="test", asset_id=rec.asset_id, check_keys=[CHECK]))
    assert _check(tid)["findings"] == ["STALE-SPYWARE"]
    login(client, "engineer")
    assert _tab(client) == ["STALE-SPYWARE"]


def test_the_shipped_check_is_about_the_spyware_pattern_and_replaces_the_old_definition():
    from app.integrations.connectors.trend_vision_one import TrendVisionOneConnector
    shipped = next(c for c in TrendVisionOneConnector.default_checks if c["key"] == CHECK)
    assert shipped["revision"] >= 6 and shipped["name"] == "Spyware/grayware pattern out of date beyond its allowance"
    # the verdict is worked out from the monitored components; Trend's overall status maps to nothing
    assert shipped["spec"]["currency"] == "components" and shipped["spec"]["healthy"] == shipped["spec"]["warning"] == []
    assert shipped["spec"]["title"] == "Spyware/grayware pattern on {name} is out of date"
    assert "Trend's own overall 'components outdated' status" in shipped["description"]


def test_component_rounds_carry_on_where_the_last_one_stopped(instance):
    """Found by running against a live tenant: the collector reads endpoints a part at a time and keeps its place,
    but the collection engine never handed that place back (it treated every run as a first, full one). Each
    round therefore re-read the same half of the estate - the endpoints longest out of contact - and the
    other half, nearly every server among them, was never read at all."""
    import httpx

    from app.engines import bootstrap
    from app.engines.collection import run_collection
    from app.models import CollectionSchedule
    from tests.connectors.test_trend_vision_one import EP, _components, _recent_endpoint

    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={"region": "eu", "component_inventory_limit": 2},
                                    secrets_encrypted=encrypt_secrets({"api_key": "test-key"}))
        s.add(trend)
        s.flush()
        bootstrap.sync_schedules(s, trend)
        tid = trend.id
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == EP:
            # 1 is the endpoint longest out of contact, 4 the one seen most recently - the order they are read in
            return httpx.Response(200, json={"items": [_recent_endpoint(n, 5 - n) for n in (1, 2, 3, 4)]})
        asked.append(request.url.path[-1])
        return httpx.Response(200, json=_components("31.15" if request.url.path[-1] != "3" else "31.09"))

    more: list[bool] = []

    def a_round() -> list[str]:
        asked.clear()
        out = run_collection(tid, "component_versions", transport=httpx.MockTransport(handler))
        assert out.status == "success"
        more.append(out.more)
        return sorted(asked)
    assert a_round() == ["1", "2"]  # as many as fit in a round (two, here)
    assert a_round() == ["3", "4"]  # was: 1 and 2 again, for ever
    # the first round says another is due at once; the one that finishes the pass does not
    assert more == [True, False]
    with session_scope() as s:
        read = sorted(r.source_id[-1] for r in s.execute(select(SourceRecord).where(SourceRecord.kind == "endpoint_components")).scalars())
        assert read == ["1", "2", "3", "4"]
        sched = s.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == tid, CollectionSchedule.category == "component_versions")).scalar_one()
        assert sorted(g[-1] for g in sched.cursor["read_at"]) == ["1", "2", "3", "4"] and [g[-1] for g in sched.cursor["behind"]] == ["3"]
        # a round is never a full collection: nothing is treated as gone, and assurance does not expect a complete set
        assert [r.is_full for r in s.execute(select(CollectionRun).where(CollectionRun.instance_id == tid)).scalars()] == [False, False]
    # (rounds are hours apart in life; here they ran within one second, so give the readings their real spacing)
    with session_scope() as s:
        sched = s.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == tid, CollectionSchedule.category == "component_versions")).scalar_one()
        sched.cursor = {**sched.cursor, "read_at": {g: _ago(hours=5 - int(g[-1])) for g in sched.cursor["read_at"]}}
    # the next pass: the endpoint found behind is read in its first round, alongside whichever has waited longest
    assert a_round() == ["1", "3"]
    # "Collect now" in the middle of a pass carries on with it: it does not start again from the beginning
    asked.clear()
    run_collection(tid, "component_versions", force_full=True, transport=httpx.MockTransport(handler))
    assert sorted(asked) == ["2", "4"]


def test_a_pass_reads_every_endpoint_once_and_the_next_run_starts_a_new_pass(instance):
    """Component versions are read once a day (and on request). One round does not reach every endpoint, so
    rounds follow each other until the pass is complete - and the next day's run reads them all again, not
    just whichever half is oldest."""
    import httpx

    from app.engines import bootstrap
    from app.engines.collection import run_collection
    from app.models import CollectionSchedule
    from tests.connectors.test_trend_vision_one import EP, _components, _recent_endpoint

    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={"region": "eu", "component_inventory_limit": 2},
                                    secrets_encrypted=encrypt_secrets({"api_key": "test-key"}))
        s.add(trend)
        s.flush()
        bootstrap.sync_schedules(s, trend)
        tid = trend.id
    asked: list[str] = []
    refuse = {"on": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == EP:
            return httpx.Response(200, json={"items": [_recent_endpoint(n, 6 - n) for n in (1, 2, 3, 4, 5)]})
        if refuse["on"]:
            return httpx.Response(500, json={"error": {"message": "unavailable"}})
        asked.append(request.url.path[-1])
        return httpx.Response(200, json=_components("31.15"))

    def a_pass() -> list[list[str]]:
        rounds = []
        for _ in range(10):
            asked.clear()
            out = run_collection(tid, "component_versions", transport=httpx.MockTransport(handler))
            rounds.append(sorted(asked))
            if not out.more:
                return rounds
        raise AssertionError("the pass never finished")

    def an_hour_passes() -> None:
        from datetime import datetime
        with session_scope() as s:
            sched = s.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == tid,
                                                               CollectionSchedule.category == "component_versions")).scalar_one()
            back = lambda v: (datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ") - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
            sched.cursor = {**sched.cursor, "read_at": {g: back(v) for g, v in sched.cursor["read_at"].items()},
                            "pass_started_at": back(sched.cursor["pass_started_at"])}

    first = a_pass()
    assert [len(r) for r in first] == [2, 2, 1]  # three rounds (two fit in one, here) ...
    assert sorted(x for r in first for x in r) == ["1", "2", "3", "4", "5"]  # ... and every endpoint exactly once
    with session_scope() as s:
        sched = s.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == tid,
                                                           CollectionSchedule.category == "component_versions")).scalar_one()
        assert sched.cursor["pass_open"] is False and (sched.daily_at, sched.interval_minutes) == ("10:00", 1440)
    an_hour_passes()
    assert sorted(x for r in a_pass() for x in r) == ["1", "2", "3", "4", "5"]  # the next run: all of them again
    # Trend refusing every request must not make the rounds chase each other for ever
    an_hour_passes()
    refuse["on"] = True
    asked.clear()
    out = run_collection(tid, "component_versions", transport=httpx.MockTransport(handler))
    assert out.more is False and asked == []
