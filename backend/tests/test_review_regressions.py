"""Regression tests for the defects found in the independent review. Every test here failed before
its fix. Synthetic data only.

Sections follow the review's findings:
  1  one reading without a verdict restarted the out-of-date allowance
  2  the component allowance ran from the last update of *any* component
  3  a reverted automatic link was made again by the next rule run
  4  an exemption was lost when its asset was linked or merged
  6  name-only rules joined a server to a workstation, and machines called "localhost"
  8  settings of the wrong kind were stored and then stopped every collection
  9  reverting a name-identified (VDI) join crashed
 10  the Endpoint Protection tabs, tiles and checks disagreed
 12  deliberately skipped records were reported as a count mismatch
(5 and 7 are connector behaviour: see tests/connectors. 11 is a screen text: see the frontend tests.)
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, text

from app.core import audit
from app.core.crypto import encrypt_secrets
from app.core.db import session_scope, utcnow
from app.engines import checks, correlation, issues, liveness
from app.integrations.base import FIRST_SEEN, KEEP_FIRST_SEEN, CategoryResult, Record, RecordIssue
from app.models import (
    Asset,
    AssetMatchingDecision,
    AssetMatchingRule,
    AssuranceResult,
    CheckDefinition,
    CheckPolicyVersion,
    CollectionRun,
    Exclusion,
    IntegrationInstance,
    Issue,
    SourceRecord,
    SystemSetting,
    User,
)
from tests.helpers import FakeConnector, FakeConnector2, collect, device, login
from tests.test_engines import _other_platform, _two_instances, _vdi

ENGINEER = audit.Actor(None, "engineer")
AGENT_CHECK = "trend_vision_one.endpoint.agent_version_status"
COMPONENT_CHECK = "trend_vision_one.endpoint.component_version"
DEFAULT_TABS = "&hide_recent=true&hide_offline=true&state=out_of_date"  # how the Endpoint Protection tabs open


def _ago(**kw) -> str:
    return (utcnow() - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _open_issues() -> list[str]:
    with session_scope() as s:
        return sorted(i.title for i in s.execute(select(Issue).where(Issue.technical_state == "open")).scalars())


def _assets_of(*source_ids: str) -> list:
    with session_scope() as s:
        by = {r.source_id: r.asset_id for r in s.execute(select(SourceRecord)).scalars()}
        return [by[x] for x in source_ids]


def _currency_check() -> None:
    """A check shaped like Trend's agent check, on the fake platform."""
    with session_scope() as s:
        s.add(CheckDefinition(
            key="fake.device.currency", name="Agent out of date", integration_type="fake", category="devices", record_kind="device",
            evaluator="state", warning=None, critical=None, freshness_minutes=120,
            spec={"field": "agent_state", "healthy": ["current"], "warning": ["old"], "critical": [], "missing": "not_applicable",
                  "currency": "agent", "since_fields": ["old_since"]}))
        s.query(CheckDefinition).filter(CheckDefinition.key == "fake.device.offline").update({"enabled": False})


# ----------------------------------------------------------------------------- 1: the first-seen clock
def test_a_reading_without_a_verdict_does_not_restart_the_out_of_date_allowance(instance):
    """Twenty days out of date and reported; one collection in which the source gave no verdict; out of
    date again at the next. The device was 'first seen out of date' just now, counted as inside its
    allowance, and the open issue was closed as verified by collection."""
    _currency_check()

    def run(state: str | None) -> tuple[str | None, list[str]]:
        marker = FIRST_SEEN if state == "old" else None if state == "current" else KEEP_FIRST_SEEN
        FakeConnector.script["devices"] = CategoryResult(records=[
            device(1, "SRV", agent_state=state, old_since=marker, endpoint_class="server")], source_reported_count=1)
        liveness.reset_cache()
        collect(instance)
        with session_scope() as s:
            since = s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one().attributes["old_since"]
            return since, [i.technical_state for i in s.execute(select(Issue).where(Issue.title.like("Agent out of date%"))).scalars()]

    first, found = run("old")
    assert first and found == []  # first seen now: inside the 7 day allowance
    twenty_days_ago = _ago(days=20)
    with session_scope() as s:
        r = s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one()
        r.attributes = {**r.attributes, "old_since": twenty_days_ago}
    assert run("old") == (twenty_days_ago, ["open"])
    # the source says neither "out of date" nor "up to date": the issue is parked as unknown (never
    # resolved on missing information) and the time it was first seen out of date is kept
    assert run("unknownVersions") == (twenty_days_ago, ["unknown"])
    assert run("old") == (twenty_days_ago, ["open"])  # was: (now, ["resolved"]) - "verified by collection"
    # the same when the status is absent altogether: the clock is kept, so it is reported again at once
    since, _ = run(None)
    assert since == twenty_days_ago
    assert run("old") == (twenty_days_ago, ["open"])
    # only a definite "up to date" clears it, and only then does a new allowance start
    assert run("current") == (None, ["resolved"])
    since, found = run("old")
    assert since not in (None, twenty_days_ago) and found == ["resolved"]


# ----------------------------------------------------------------------------- Trend-typed records
def _trend() -> object:
    now = utcnow()
    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={}, secrets_encrypted=encrypt_secrets({"api_key": "x"}))
        s.add(trend)
        s.flush()
        for cat in ("endpoints", "component_versions"):
            s.add(CollectionRun(instance_id=trend.id, category=cat, status="success", stage="complete", started_at=now, finished_at=now,
                                pagination_complete=True))
        return trend.id


def _endpoint(tid, n: int, name: str, comps: dict | None = None, **attrs) -> None:
    now = utcnow()
    with session_scope() as s:
        a = Asset(asset_type="physical_server", display_name=name)
        s.add(a)
        s.flush()
        s.add(SourceRecord(instance_id=tid, integration_type="trend_vision_one", category="endpoints", kind="endpoint", source_id=f"g{n}",
                           name=name, identifiers={}, content_hash=f"h{n}", first_seen_at=now, last_seen_at=now, asset_id=a.id,
                           asset_type="physical_server", attributes={"endpoint_class": "server", "last_connected_at": _ago(minutes=5), **attrs}))
        if comps is not None:
            s.add(SourceRecord(instance_id=tid, integration_type="trend_vision_one", category="component_versions", kind="endpoint_components",
                               source_id=f"g{n}", name=name, identifiers={}, content_hash=f"c{n}", first_seen_at=now, last_seen_at=now,
                               attributes={"components": comps}))
    liveness.reset_cache()


def _check(tid, key: str) -> dict:
    """What the check reports, by device name."""
    with session_scope() as s:
        chk = s.execute(select(CheckDefinition).where(CheckDefinition.key == key)).scalar_one()
        ev = checks.evaluate_check(s, chk, s.get(IntegrationInstance, tid), utcnow())
        names = {r.id: r.name for r in s.execute(select(SourceRecord)).scalars()}
        return {"state": ev.state, "findings": sorted(f.record.name for f in ev.findings),
                "severity": {f.record.name: f.severity for f in ev.findings},
                "unknown": sorted(names[i] for i in ev.unknown_ids), "healthy": sorted(names[i] for i in ev.healthy_ids),
                "cleared": sorted(names[i] for i in ev.cleared_ids)}


def _tab(client, focus: str, extra: str = DEFAULT_TABS) -> list[str]:
    body = client.get(f"/api/security/trend-agents?page_size=100&endpoint_class=server&focus={focus}{extra}").json()
    return sorted(i["name"] for i in body["items"])


def _row(client, name: str, focus: str = "agent") -> dict:
    return client.get(f"/api/security/trend-agents?page_size=5&state=all&focus={focus}&q={name}").json()["items"][0]


# ----------------------------------------------------------------------------- 2: component allowance
def test_component_allowance_runs_from_when_the_components_were_first_seen_out_of_date(client, instance):
    """Decision: components may be out of date for the allowance (48 hours), counted from when they were
    first seen out of date. It used to be counted from the most recent update of *any* component, so a
    device with one pattern still updating and another stuck for a month was never reported."""
    tid = _trend()
    outdated = {"component_version": "outdatedVersion", "components_out_of_date": True, "agent_out_of_date": False,
                "agent_version_status": "latestVersion"}
    _endpoint(tid, 1, "STUCK-ENGINE", **outdated, components_out_of_date_since=_ago(days=30), components_updated_at=_ago(hours=2))
    _endpoint(tid, 2, "JUST-NOW", **outdated, components_out_of_date_since=_ago(hours=1), components_updated_at=_ago(days=30))
    got = _check(tid, COMPONENT_CHECK)
    assert got["findings"] == ["STUCK-ENGINE"] and got["healthy"] == ["JUST-NOW"]
    login(client, "engineer")
    assert _tab(client, "components") == ["STUCK-ENGINE"]
    assert _row(client, "STUCK-ENGINE", "components")["components_verdict"] == "overdue"
    assert _row(client, "JUST-NOW", "components")["components_verdict"] == "recent"


def test_the_shipped_component_check_measures_from_first_seen_out_of_date():
    from app.integrations.connectors.trend_vision_one import TrendVisionOneConnector
    by = {c["key"]: c for c in TrendVisionOneConnector.default_checks}
    assert by[COMPONENT_CHECK]["spec"]["since_fields"] == ["components_out_of_date_since"]
    # the revision is what carries the corrected definition to an installation that already has the check
    assert by[COMPONENT_CHECK]["revision"] >= 4 and by[AGENT_CHECK]["revision"] >= 4


def _component_check_as_an_older_release_left_it(history: list[tuple[str, dict]], revision: int, system_version: int | None) -> None:
    """Put the component check, its version history and the stored revision back to how an earlier release
    left them. ``history``: one (who, spec) per version, oldest first."""
    with session_scope() as s:
        c = s.execute(select(CheckDefinition).where(CheckDefinition.key == COMPONENT_CHECK)).scalar_one()
        s.execute(text("alter table check_policy_versions disable trigger user"))  # test-only rewind of history
        s.execute(text("delete from check_policy_versions where check_id = :c"), {"c": c.id})
        s.execute(text("alter table check_policy_versions enable trigger user"))
        for n, (who, spec) in enumerate(history, start=1):
            s.add(CheckPolicyVersion(check_id=c.id, version=n, actor=who, snapshot={"spec": spec, "applicability": []}))
        c.spec, c.applicability, c.version = history[-1][1], [], len(history)
        for key, value in (("checks.builtin_revisions", revision), ("checks.builtin_versions", system_version)):
            row = s.get(SystemSetting, key)
            row.value = {**{k: v for k, v in (row.value or {}).items() if k != COMPONENT_CHECK},
                         **({COMPONENT_CHECK: value} if value is not None else {})}


def _component_check_after_an_upgrade() -> dict:
    with session_scope() as s:
        checks.seed_default_checks(s)
    with session_scope() as s:
        return dict(s.execute(select(CheckDefinition.spec).where(CheckDefinition.key == COMPONENT_CHECK)).scalar_one())


def test_the_corrected_component_check_reaches_an_installation_whatever_its_history():
    """Found by rehearsing the upgrade on a database built by the previous release: the corrected check did
    not arrive. 'Has an administrator edited this?' was answered by comparing a version number with a
    revision number, which only agree on an installation that started at revision 1 - so anywhere else the
    check was taken to be edited and kept measuring from the last update of any component."""
    from app.integrations.connectors.trend_vision_one import TrendVisionOneConnector
    shipped = next(c for c in TrendVisionOneConnector.default_checks if c["key"] == COMPONENT_CHECK)["spec"]
    corrected = ["components_out_of_date_since"]
    old = {**shipped, "since_fields": ["components_updated_at", "components_out_of_date_since"]}  # revision 3
    system, update = "system", "system (built-in definition update)"

    # first installed at revision 3 and never touched since
    _component_check_as_an_older_release_left_it([(system, old)], revision=3, system_version=None)
    assert _component_check_after_an_upgrade() == shipped
    # already upgraded once by the first build of this release, which recorded revision 4 but kept the old spec
    _component_check_as_an_older_release_left_it([(system, old), (update, old)], revision=4, system_version=2)
    assert _component_check_after_an_upgrade() == shipped
    # an administrator added a policy to the check (a new version, but the definition is still as shipped)
    _component_check_as_an_older_release_left_it([(system, old), ("Sam Admin", old)], revision=3, system_version=None)
    assert _component_check_after_an_upgrade() == shipped

    # an administrator changed what the check tests: their definition is kept, the time field is still corrected
    theirs = {**old, "warning": [], "critical": ["outdatedVersion"]}
    _component_check_as_an_older_release_left_it([(system, old), ("Sam Admin", theirs)], revision=3, system_version=None)
    assert _component_check_after_an_upgrade() == {**theirs, "since_fields": corrected}
    # ...and stays theirs at every later release, even after the system has updated the check in between
    _component_check_as_an_older_release_left_it([(system, old), ("Sam Admin", theirs), (update, theirs)], revision=4, system_version=3)
    assert _component_check_after_an_upgrade() == {**theirs, "since_fields": corrected}
    # a time field they chose themselves is not replaced
    own = {**old, "since_fields": ["last_scanned_at"]}
    _component_check_as_an_older_release_left_it([(system, old), ("Sam Admin", own)], revision=3, system_version=None)
    assert _component_check_after_an_upgrade() == own
    # nothing more to do on the next start
    with session_scope() as s:
        assert checks.seed_default_checks(s) == 0


# ----------------------------------------------------------------------------- 3: reverts that stick
def _serial_rule() -> None:
    with session_scope() as s:
        s.add(AssetMatchingRule(name="serial", source_type="fake", target_type="fake", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))


def _revert_the_link(source_id: str | None = None) -> None:
    with session_scope() as s:
        q = select(AssetMatchingDecision).where(AssetMatchingDecision.decision == "auto_linked", AssetMatchingDecision.status == "active")
        if source_id:
            q = q.where(AssetMatchingDecision.source_record_id == select(SourceRecord.id).where(SourceRecord.source_id == source_id).scalar_subquery())
        correlation.revert_decision(s, s.execute(q).scalar_one(), ENGINEER)


def test_a_reverted_link_made_by_the_scheduled_rule_run_is_not_made_again(instance):
    """The rules run every five minutes. A link they made, once reverted by an engineer, was made again
    at the next run - from either side."""
    b = _two_instances(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "srv-a", serial="S1")], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, "srv-b", serial="S1")], source_reported_count=1)
    collect(b)
    _serial_rule()
    with session_scope() as s:
        assert correlation.apply_rules(s, audit.SYSTEM)["linked"] == 1
    a1, a2 = _assets_of("1", "2")
    assert a1 == a2
    _revert_the_link()
    a1, a2 = _assets_of("1", "2")
    assert a1 != a2
    for _ in range(2):
        with session_scope() as s:
            assert correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False)["linked"] == 0
    a1, a2 = _assets_of("1", "2")
    assert a1 != a2
    with session_scope() as s:  # recorded as a deliberate separation, in both directions
        rejected = {(d.source_record_id, d.asset_id) for d in s.execute(select(AssetMatchingDecision).where(
            AssetMatchingDecision.decision == "rejected", AssetMatchingDecision.status == "active")).scalars()}
        ids = {r.source_id: (r.id, r.asset_id) for r in s.execute(select(SourceRecord)).scalars()}
        assert rejected == {(ids["1"][0], ids["2"][1]), (ids["2"][0], ids["1"][1])}


def test_a_reverted_link_made_at_collection_is_not_made_again_from_the_other_side(instance):
    """The same, for a link made as the record was first collected (no previous asset to go back to)."""
    b = _two_instances(instance)
    _serial_rule()
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "srv-a", serial="S1")], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, "srv-b", serial="S1")], source_reported_count=1)
    collect(b)
    a1, a2 = _assets_of("1", "2")
    assert a1 == a2
    _revert_the_link()
    with session_scope() as s:
        assert correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False)["linked"] == 0
    a1, a2 = _assets_of("1", "2")
    assert a1 != a2


def test_a_reverted_successor_adoption_is_not_adopted_again(instance):
    b = _two_instances(instance)

    def laptop(sid, name, **kw):
        return device(sid, name, asset_type="windows_laptop", **kw)
    FakeConnector.script["devices"] = CategoryResult(records=[laptop(1, "LT-1", serial="A1")], source_reported_count=1)
    collect(instance)
    FakeConnector.script["devices"] = CategoryResult(records=[laptop(10, "LT-1", serial="B-OTHER")], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        correlation.manual_link(s, by["10"], s.get(Asset, by["1"].asset_id), ENGINEER)
    # platform A re-registers the laptop: the old entry disappears, a new one with the same name appears
    FakeConnector.script["devices"] = CategoryResult(records=[Record(
        kind="device", source_id="2", name="LT-1", asset_type="windows_laptop", identifiers={"hostname": "LT-1"}, attributes={})],
        source_reported_count=1)
    collect(instance)
    with session_scope() as s:
        correlation.sync_asset_presence(s)
    a2, a10 = _assets_of("2", "10")
    assert a2 == a10  # adopted
    _revert_the_link("2")
    for _ in range(2):
        with session_scope() as s:
            correlation.sync_asset_presence(s)
    a2, a10 = _assets_of("2", "10")
    assert a2 != a10  # was: adopted again by the next presence sync


# ----------------------------------------------------------------------------- 4: exemptions follow the device
def _exempt_the_open_issue() -> None:
    with session_scope() as s:
        u = User(entra_oid="x", email="mgr@example.test", display_name="Mgr", role="it_manager")
        s.add(u)
        s.flush()
        issue = s.execute(select(Issue).where(Issue.technical_state == "open")).scalar_one()
        assert issue.asset_id is not None
        issues.exclude_from_check(s, [issue], u, "appliance - cannot report in")


def test_an_exemption_follows_its_device_when_the_rules_link_it_to_another_asset(instance):
    """An engineer exempts a device from a check. Later a second platform starts reporting the same
    machine and the rule run moves the record into that asset. The exemption stayed behind on the
    emptied asset and the issue came back."""
    b = _two_instances(instance)
    silent = CategoryResult(records=[device(1, "srv-a", serial="S1", last_contact_at=(utcnow() - timedelta(hours=5)).isoformat())],
                            source_reported_count=1)
    FakeConnector.script["devices"] = silent
    collect(instance)
    assert _open_issues() == ["Device offline: srv-a"]
    _exempt_the_open_issue()
    collect(instance)
    assert _open_issues() == []
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, "srv-a", serial="S1")], source_reported_count=1)
    collect(b)
    _serial_rule()
    with session_scope() as s:
        assert correlation.apply_rules(s, audit.SYSTEM)["linked"] == 1
    FakeConnector.script["devices"] = silent
    collect(instance)
    assert _open_issues() == []  # was: ["Device offline: srv-a"]
    with session_scope() as s:
        ex = s.execute(select(Exclusion)).scalar_one()
        rec = s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one()
        assert ex.asset_id == rec.asset_id and s.get(Asset, ex.asset_id).status == "active"
        d = s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.decision == "auto_linked",
                                                          AssetMatchingDecision.status == "active")).scalar_one()
        assert d.reason["moved_exclusion_ids"] == [str(ex.id)]  # transparent, and reversible:
        correlation.revert_decision(s, d, ENGINEER)
    with session_scope() as s:
        ex = s.execute(select(Exclusion)).scalar_one()
        rec = s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one()
        assert ex.asset_id == rec.asset_id  # back with the record on its own asset
    collect(instance)
    assert _open_issues() == []


def test_an_exemption_follows_its_device_through_a_manual_merge_and_back(instance):
    b = _two_instances(instance)
    silent = CategoryResult(records=[device(1, "srv-a", serial="S1", last_contact_at=(utcnow() - timedelta(hours=5)).isoformat())],
                            source_reported_count=1)
    FakeConnector.script["devices"] = silent
    collect(instance)
    _exempt_the_open_issue()
    FakeConnector.script["devices"] = CategoryResult(records=[device(2, "srv-a-mgmt", serial="S2")], source_reported_count=1)
    collect(b)
    with session_scope() as s:
        by = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        source, target = by["1"].asset_id, by["2"].asset_id
        d = correlation.merge_assets(s, s.get(Asset, source), s.get(Asset, target), ENGINEER)
        s.flush()
        merge_id = d.id
    FakeConnector.script["devices"] = silent
    collect(instance)
    assert _open_issues() == []  # was: the issue returned after the merge
    with session_scope() as s:
        assert s.execute(select(Exclusion)).scalar_one().asset_id == target
        correlation.revert_decision(s, s.get(AssetMatchingDecision, merge_id), ENGINEER)
    with session_scope() as s:
        assert s.execute(select(Exclusion)).scalar_one().asset_id == source
    collect(instance)
    assert _open_issues() == []


# ----------------------------------------------------------------------------- 6: what a name may join
def test_a_server_record_is_not_joined_to_a_workstation_asset_by_name(instance, any_platform_rules):
    """The shipped rules join servers and VMs on the computer name alone and say workstations are left
    out - but only the incoming record's type was checked, so a VM was joined to a workstation asset
    that happened to carry the same name. Which way round it went depended on collection order."""
    other = _other_platform()
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "RECEPTION", asset_type="windows_desktop", serial="PC-1")],
                                                     source_reported_count=1)
    collect(instance)
    FakeConnector2.script["devices"] = CategoryResult(records=[device(2, "reception", asset_type="virtual_machine", serial="VM-2")],
                                                      source_reported_count=1)
    collect(other)
    with session_scope() as s:
        correlation.apply_rules(s, audit.SYSTEM)
    a1, a2 = _assets_of("1", "2")
    assert a1 != a2
    # two servers with one name are still the same machine (names are unique; a rebuilt server keeps its name)
    FakeConnector.script["devices"] = CategoryResult(records=[device(3, "APP01", asset_type="physical_server", serial="HW-3")],
                                                     source_reported_count=1)
    collect(instance)
    FakeConnector2.script["devices"] = CategoryResult(records=[device(4, "app01", asset_type="virtual_machine", serial="VM-4")],
                                                      source_reported_count=1)
    collect(other)
    a3, a4 = _assets_of("3", "4")
    assert a3 == a4


def test_machines_called_localhost_are_not_joined_by_that_name(instance, any_platform_rules):
    other = _other_platform()
    FakeConnector.script["devices"] = CategoryResult(records=[Record(
        kind="device", source_id="1", name="localhost", asset_type="physical_server", identifiers={"hostname": "localhost.localdomain"},
        attributes={})], source_reported_count=1)
    collect(instance)
    FakeConnector2.script["devices"] = CategoryResult(records=[Record(
        kind="device", source_id="2", name="localhost", asset_type="virtual_machine", identifiers={"hostname": "localhost"}, attributes={})],
        source_reported_count=1)
    collect(other)
    with session_scope() as s:
        correlation.apply_rules(s, audit.SYSTEM)
    a1, a2 = _assets_of("1", "2")
    assert a1 != a2


# ----------------------------------------------------------------------------- 9: reverting a VDI join
def test_reverting_a_name_identified_join_gives_the_record_its_own_asset_again(instance):
    """Folding name-identified duplicates together deletes the emptied asset, so the decision's
    'previous asset' no longer exists. Reverting it raised AttributeError."""
    b = _two_instances(instance)
    for inst, sid in ((instance, 1), (b, 9)):
        FakeConnector.script["devices"] = CategoryResult(records=[device(sid, "VDI-042", asset_type="virtual_machine")],
                                                         source_reported_count=1)
        collect(inst)
    _vdi()
    with session_scope() as s:
        assert correlation.sync_asset_presence(s)["vdi_merged"] == 1
    a1, a9 = _assets_of("1", "9")
    assert a1 == a9
    with session_scope() as s:
        d = s.execute(select(AssetMatchingDecision).where(
            AssetMatchingDecision.decision == "auto_linked", AssetMatchingDecision.status == "active",
            AssetMatchingDecision.previous_asset_id.is_not(None))).scalar_one()
        assert s.get(Asset, d.previous_asset_id) is None
        correlation.revert_decision(s, d, ENGINEER)  # was: AttributeError
    a1, a9 = _assets_of("1", "9")
    assert a1 != a9
    with session_scope() as s:
        assert {s.get(Asset, a).status for a in (a1, a9)} == {"active"}
        assert correlation.sync_asset_presence(s)["vdi_merged"] == 0  # and the join is not made again
    a1, a9 = _assets_of("1", "9")
    assert a1 != a9


# ----------------------------------------------------------------------------- 8: settings
def test_settings_refuse_what_cannot_be_understood_and_a_save_changes_only_what_it_names(client, instance):
    login(client, "administrator")

    def put(key, value):
        return client.put(f"/api/settings/{key}", json={"value": value})

    def get(key):
        return client.get("/api/settings").json()[key]["value"]

    # the entered latest versions
    assert put("trend_reference_versions", {"agent": {"server": "202612", "workstation": "202611"},
                                            "components": {"Virus Pattern": "19.500.00"}}).status_code == 200
    assert put("trend_reference_versions", {"agent": {"server": "202701"}}).status_code == 200
    assert get("trend_reference_versions") == {"agent": {"server": "202701", "workstation": "202611"},
                                               "components": {"Virus Pattern": "19.500.00"}}  # was: workstation and components wiped
    for bad in ({"agent": "202701"}, {"components": ["x"]}, {"agent": {"laptop": "1.0"}}, {"agent": {"server": 202701}}, {"agents": {}}):
        assert put("trend_reference_versions", bad).status_code == 400, bad  # was: 200, and the stored versions were wiped
    assert put("trend_reference_versions", {"components": {"Virus Pattern": ""}}).status_code == 200  # "" clears one entry
    assert get("trend_reference_versions") == {"agent": {"server": "202701", "workstation": "202611"}, "components": {}}

    # the allowances
    assert put("trend_currency", {"server": {"agent_days": 30, "component_hours": 96, "agent_online_days": 14},
                                  "workstation": {"agent_days": 21}}).status_code == 200
    assert put("trend_currency", {"server": {"component_hours": 72}}).status_code == 200
    saved = get("trend_currency")
    assert (saved["server"]["agent_days"], saved["server"]["component_hours"], saved["server"]["agent_online_days"]) == (30, 72, 14)
    assert saved["workstation"]["agent_days"] == 21  # was: everything not sent went back to its default
    for bad in ({"server": "strict"}, {"workstation": 5}, {"laptop": {"agent_days": 1}}, {"server": {"agent_dayz": 3}},
                {"server": {"agent_days": True}}, {"server": {"agent_days": 2.5}}):
        assert put("trend_currency", bad).status_code == 400, bad
    assert get("trend_currency") == saved

    # name-identified (VDI) devices: read by every collection, check and correlation run
    for bad in ({"name_prefixes": ["vdi-"], "purge_superseded_after_days": True}, {"name_prefixes": "vdi-"},
                {"name_prefixes": ["vdi-"], "exempt_platforms": 5}, {"name_prefixes": ["vdi-"], "exempt_checks": "coverage.x"},
                {"name_prefixes": ["vdi-"], "exempt_checks": [1, 2]}):
        assert put("vdi", bad).status_code == 400, bad  # was: stored, and the next collection of every integration raised
    assert put("vdi", {"name_prefixes": ["vdi-"], "exempt_checks": ["coverage.custom"]}).status_code == 200
    assert put("vdi", {"purge_superseded_after_days": 30}).status_code == 200
    vdi = get("vdi")
    assert vdi["name_prefixes"] == ["vdi-"] and vdi["exempt_checks"] == ["coverage.custom"] and vdi["purge_superseded_after_days"] == 30

    # correlation threshold and reminder hour
    for bad in ("high", 0, 1, True, None):
        assert put("correlation", {"auto_link_threshold": bad}).status_code == 400, bad  # 0 would have linked everything
    assert put("correlation", {"auto_link_threshold": 0.9}).status_code == 200
    for bad in (99, "14", 7.5, True):
        assert put("daily_review", {"reminder_hour": bad}).status_code == 400, bad
    assert put("daily_review", {"reminder_hour": 9}).status_code == 200


def test_a_stored_setting_of_the_wrong_kind_never_stops_collection_or_correlation(instance):
    """Whatever is already in the database (saved by an earlier release, or edited by hand), reading a
    setting returns something usable. One bad value used to fail every collection of every integration."""
    from app.engines import naming
    from app.worker import scheduler
    with session_scope() as s:
        s.add(SystemSetting(key="vdi", value={"name_prefixes": "vdi-", "exempt_platforms": 5, "exempt_checks": "coverage.x",
                                              "purge_superseded_after_days": "soon", "group_label": 7}))
        s.add(SystemSetting(key="correlation", value={"auto_link_threshold": "high"}))
        s.add(SystemSetting(key="daily_review", value={"reminder_hour": "noon"}))
    FakeConnector.script["devices"] = CategoryResult(records=[device(1, "srv")], source_reported_count=1)
    out = collect(instance)
    assert out.status == "success"
    with session_scope() as s:
        run = s.get(CollectionRun, out.run_id)
        assert not any("Post-processing" in w for w in run.warnings or [])
        assert s.execute(select(SourceRecord).where(SourceRecord.source_id == "1")).scalar_one().asset_id is not None
        cfg = naming.settings(s)
        assert cfg["name_prefixes"] == [] and cfg["exempt_platforms"] == naming.DEFAULT_EXEMPT_PLATFORMS
        assert cfg["purge_superseded_after_days"] == 7 and cfg["group_label"] == "VDI"
        assert correlation.Matcher(s).threshold == correlation.DEFAULT_AUTO_LINK_THRESHOLD
        correlation.sync_asset_presence(s)
        scheduler._review_reminder(s, utcnow())  # must not raise
    for stored, expected in (({"auto_link_threshold": 0}, 0.85), ({"auto_link_threshold": True}, 0.85), (None, 0.85),
                             ({"auto_link_threshold": 0.6}, 0.6)):
        assert correlation.auto_link_threshold(stored) == expected


# ----------------------------------------------------------------------------- 10: tabs, tiles and checks agree
def test_the_agent_tab_lists_exactly_what_the_agent_check_reports(client, instance):
    """The tab says 'this list is what raises agent issues'. It listed devices for which Trend gave no
    status, on a version comparison the check does not make."""
    tid = _trend()
    behind = {"agent_version": "202606", "agent_release_latest": "202612"}
    _endpoint(tid, 1, "NO-VERDICT", **behind, agent_version_status="unknownVersions", agent_out_of_date=None)
    _endpoint(tid, 2, "NO-STATUS", **behind, agent_version_status=None, agent_out_of_date=None)
    _endpoint(tid, 3, "OVERDUE", agent_version="202611", agent_release_latest="202612", agent_version_status="updateRecommended",
              agent_out_of_date=True, agent_out_of_date_since=_ago(days=30))
    _endpoint(tid, 4, "WITHIN-ALLOWANCE", agent_version="202611", agent_release_latest="202612", agent_version_status="updateRecommended",
              agent_out_of_date=True, agent_out_of_date_since=_ago(days=1))
    _endpoint(tid, 5, "CURRENT", agent_version="202612", agent_release_latest="202612", agent_version_status="latestVersion",
              agent_out_of_date=False)
    login(client, "engineer")
    got = _check(tid, AGENT_CHECK)
    assert got["findings"] == ["OVERDUE"] and got["unknown"] == ["NO-VERDICT"] and "NO-STATUS" in got["cleared"]
    assert _tab(client, "agent") == got["findings"]  # was: also NO-VERDICT and NO-STATUS
    assert _tab(client, "agent", "&state=out_of_date") == ["OVERDUE", "WITHIN-ALLOWANCE"]
    assert _row(client, "NO-VERDICT")["agent_verdict"] == "unknown" and _row(client, "NO-VERDICT")["agent_problem"] is False


def test_an_entered_latest_agent_version_takes_part_in_the_check(client, instance):
    """Decision: a latest version entered in System Settings affects the checks, not only the screen.
    Trend's own verdict still governs: a device it calls up to date is never reported."""
    tid = _trend()
    # none of these is beyond N-2 of what Trend offers (202611); all are far behind the entered 202612... once it is entered
    old = {"agent_version": "202609", "agent_release_latest": "202611"}
    _endpoint(tid, 1, "NO-VERDICT", **old, agent_version_status="unknownVersions", agent_out_of_date=None)
    _endpoint(tid, 2, "RECENTLY-OUT", **old, agent_version_status="updateRecommended", agent_out_of_date=True,
              agent_out_of_date_since=_ago(days=1))
    _endpoint(tid, 3, "UP-TO-DATE-PER-TREND", **old, agent_version_status="controlledLatestVersion", agent_out_of_date=False)
    _endpoint(tid, 4, "NO-STATUS", **old, agent_version_status=None, agent_out_of_date=None)
    _endpoint(tid, 5, "OFFLINE", **old, agent_version_status="updateRecommended", agent_out_of_date=True,
              agent_out_of_date_since=_ago(days=1), last_connected_at=_ago(days=40))
    login(client, "administrator")
    assert _check(tid, AGENT_CHECK)["findings"] == [] and _tab(client, "agent") == []
    assert client.put("/api/settings/trend_reference_versions", json={"value": {"agent": {"server": "202612"}}}).status_code == 200
    got = _check(tid, AGENT_CHECK)
    # three releases behind the entered latest (allowance: two): reported without the time allowance,
    # and where Trend gave no verdict the entered version is the evidence
    assert got["findings"] == ["NO-VERDICT", "RECENTLY-OUT"] and got["severity"]["NO-VERDICT"] == "warning"
    assert "UP-TO-DATE-PER-TREND" in got["healthy"] and {"NO-STATUS", "OFFLINE"} <= set(got["cleared"])
    assert _tab(client, "agent") == got["findings"]
    row = _row(client, "NO-VERDICT")
    assert (row["agent_verdict"], row["agent_by_entered_version"], row["agent_beyond_versions"], row["agent_problem"]) == \
        ("overdue", True, True, True)
    assert _row(client, "OFFLINE")["agent_verdict"] == "offline" and _row(client, "UP-TO-DATE-PER-TREND")["agent_verdict"] == "current"
    # the allowance still applies to the entered version: three behind is fine at N-3
    assert client.put("/api/settings/trend_currency", json={"value": {"server": {"agent_versions_behind": 3}}}).status_code == 200
    assert _check(tid, AGENT_CHECK)["findings"] == [] and _tab(client, "agent") == []


def test_an_entered_latest_component_version_takes_part_in_the_check(client, instance):
    tid = _trend()
    seen = {"Virus Pattern": {"version": "19.500.00"}, "Scan Engine": {"version": "23.0"}}
    old = {"Virus Pattern": {"version": "19.100.00"}, "Scan Engine": {"version": "23.0"}}
    recently = {"component_version": "outdatedVersion", "components_out_of_date": True, "components_out_of_date_since": _ago(hours=1)}
    _endpoint(tid, 1, "ON-LATEST", comps=seen, component_version="latestVersion", components_out_of_date=False)
    _endpoint(tid, 2, "FAR-BEHIND", comps=old, **recently)
    _endpoint(tid, 3, "JUST-OUTDATED", comps=seen, **recently)
    _endpoint(tid, 4, "FAR-BEHIND-BUT-CURRENT-PER-TREND", comps=old, component_version="latestVersion", components_out_of_date=False)
    for n, v in enumerate(("19.200.00", "19.300.00", "19.400.00"), start=10):  # the releases in between, seen on other devices
        _endpoint(tid, n, f"OTHER-{n}", comps={"Virus Pattern": {"version": v}}, component_version="latestVersion", components_out_of_date=False)
    login(client, "administrator")
    assert _check(tid, COMPONENT_CHECK)["findings"] == [] and _tab(client, "components") == []  # all inside the 48 hours
    assert client.put("/api/settings/trend_reference_versions", json={"value": {"components": {"Virus Pattern": "19.500.00"}}}).status_code == 200
    got = _check(tid, COMPONENT_CHECK)
    assert got["findings"] == ["FAR-BEHIND"]  # four releases behind the entered latest: no time allowance
    assert _tab(client, "components") == got["findings"]
    row = _row(client, "FAR-BEHIND", "components")
    assert (row["components_verdict"], row["components_beyond_versions"], row["components_problem"]) == ("overdue", True, True)
    assert _row(client, "JUST-OUTDATED", "components")["components_verdict"] == "recent"
    assert _row(client, "FAR-BEHIND-BUT-CURRENT-PER-TREND", "components")["components_verdict"] == "current"


def test_a_component_with_no_version_is_not_counted_as_within_the_allowance(client, instance):
    tid = _trend()
    _endpoint(tid, 1, "GOOD", comps={"Virus Pattern": {"version": "19.500.00"}, "Scan Engine": {"version": "23.0"}},
              component_version="latestVersion", components_out_of_date=False, agent_out_of_date=False)
    _endpoint(tid, 2, "ENGINE-NOT-REPORTED", comps={"Virus Pattern": {"version": "19.500.00"}, "Scan Engine": {"version": None}},
              component_version=None, components_out_of_date=None, agent_out_of_date=False)
    login(client, "engineer")
    row = _row(client, "ENGINE-NOT-REPORTED", "components")
    assert {c["name"]: c["behind"] for c in row["tracked_components"]} == {"Virus Pattern": False, "Scan Engine": None}
    # the screen printed "All 2 within N-2" from components_behind_entered == 0; the unknown one is now counted
    assert (row["components_behind_entered"], row["components_unknown"]) == (0, 1)
    assert _row(client, "GOOD", "components")["components_unknown"] == 0


def test_a_tile_counts_the_devices_its_check_reports_not_the_ones_exempted_from_it(client, instance):
    """Tile 'Agent end of life': 3. The list behind it: 3. The agent tab: 2. The check: 2 - one device
    had been exempted from the check by an engineer."""
    tid = _trend()
    for n in (1, 2, 3, 4):
        _endpoint(tid, n, f"EOL-{n}", agent_version_status="agentEndOfLife", agent_out_of_date=True, agent_out_of_date_since=_ago(days=30))
    with session_scope() as s:
        by = {r.name: r for r in s.execute(select(SourceRecord)).scalars()}
        s.add(Exclusion(kind="other", asset_id=by["EOL-1"].asset_id, check_keys=[AGENT_CHECK], reason="legacy OS, accepted", owner_name="x"))
        s.add(Exclusion(kind="custom", name_pattern="eol-2*", check_keys=[AGENT_CHECK], reason="lab", owner_name="x"))
        s.add(Exclusion(kind="custom", source_record_id=by["EOL-3"].id, check_keys=[COMPONENT_CHECK], reason="another check", owner_name="x"))
    login(client, "engineer")
    base = "integration_type=trend_vision_one&kind=endpoint&exclude_vdi=true"

    def tile(extra=""):
        groups = client.get(f"/api/records/breakdown?field=agent_version_status&{base}{extra}").json()["groups"]
        return sum(g["count"] for g in groups if g["value"] == "agentEndOfLife")

    def listed(extra=""):
        return client.get(f"/api/records?{base}&f.agent_version_status=agentEndOfLife{extra}").json()["total"]
    reported = _check(tid, AGENT_CHECK)["findings"]
    assert reported == ["EOL-3", "EOL-4"]
    assert _tab(client, "agent", DEFAULT_TABS + "&agent_eol=true") == reported
    assert tile(f"&exempt_check={AGENT_CHECK}") == listed(f"&exempt_check={AGENT_CHECK}") == len(reported)
    assert tile() == listed() == 4  # the plain inventory stays complete


# ----------------------------------------------------------------------------- 12: assurance and skipped records
def test_deliberately_skipped_records_are_not_an_assurance_count_mismatch(instance):
    """The source reports 7 records; 2 are collected and 5 deliberately left out. The collection itself
    counted that as complete, but its assurance result said 'source reports 7 records, 2 retrieved'."""
    FakeConnector.script["devices"] = CategoryResult(
        records=[device(1), device(2)], source_reported_count=7,
        skipped=[RecordIssue("device:3", "stale duplicate"), RecordIssue("node_class:X", "not devices", {"count": 4})])
    out = collect(instance)
    assert out.status == "success"
    with session_scope() as s:
        run = s.get(CollectionRun, out.run_id)
        assert run.skipped_count == 5  # records, not lines
        a = s.execute(select(AssuranceResult).where(AssuranceResult.run_id == out.run_id, AssuranceResult.is_latest.is_(True))).scalar_one()
        codes = [e["code"] for e in a.exceptions]
        assert "source_count_mismatch" not in codes and "records_skipped" in codes
    # ...and a real shortfall is still reported, with the skipped ones accounted for
    FakeConnector.script["devices"] = CategoryResult(records=[device(1), device(2)], source_reported_count=9,
                                                     skipped=[RecordIssue("device:3", "stale duplicate", {"count": None})])
    out = collect(instance)
    with session_scope() as s:
        a = s.execute(select(AssuranceResult).where(AssuranceResult.run_id == out.run_id, AssuranceResult.is_latest.is_(True))).scalar_one()
        mismatch = [e["message"] for e in a.exceptions if e["code"] == "source_count_mismatch"]
        assert mismatch == ["source reports 9 records, 3 retrieved (1 of them deliberately skipped)"]
