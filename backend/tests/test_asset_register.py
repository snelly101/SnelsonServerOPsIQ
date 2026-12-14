"""The Assets integration: a workbook upload in place of an API, the comparison with Entra ID and
Intune, and the in store / in transit table. All data here is made up."""
from __future__ import annotations

import io
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, text

from app.core.db import session_scope, utcnow
from app.engines import asset_register, assurance
from app.integrations.base import UploadRejected
from app.integrations.connectors import asset_register as connector
from app.models import (
    AssuranceResult,
    AuditLog,
    CollectionRun,
    CollectionSchedule,
    IntegrationInstance,
    IntegrationUpload,
    SourceRecord,
)
from tests.helpers import login

HEADINGS = ["Name", "Type", "Sub type", "With", "Job title", "Location", "Status", "Compliance"]


def workbook(rows: list[list[Any]], headings: list[Any] | None = None, lead_in: int = 0, sheet: str = "Assets") -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for _ in range(lead_in):
        ws.append(["Exported from the asset system"])
    ws.append(HEADINGS if headings is None else headings)
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


ROWS = [
    ["ZT1001", "Dell", "Pro 14", "Sam Example", "Engineer", None, "In Use", "Compliant"],
    ["zt1002", "Lenovo", "L14 Gen 3", "Alex Example", None, None, None, None],
    ["F2LXK1ABCD", "Apple", "iPhone 16e", "Sam Example", None, None, None, None],
    ["DMQ1234567", "Apple", "iPad A16", "Jo Example", None, None, None, None],
    [7700900001, "SIM", "O2", "Jo Example", None, None, None, None],  # Excel hands a number back as a number
    ["HQ-APP-01", "Server", None, None, None, "Prospect House Data Centre › Comms Room", "In Use", None],
    ["ZT1003", "Dell", "Pro 14", None, None, "Prospect House In Store › Store Room", "In Store", None],
    ["ZT1004", "Dell", "Pro 14", None, None, "Prospect House In Store", None, None],
    ["ZT1005", "Lenovo", "L14 Gen 3", None, None, "In Transit Harrison House › To Harrison House", "In Transit", None],
    ["F2LXK2WXYZ", "Apple", "iPhone 16e", None, None, "Harrison House In Store", None, None],
    ["ZT1006", "Dell", None, None, None, None, "In Store", None],  # in store by its status alone
    ["ZT1007", "Dell", "Pro 14", None, None, "Prospect House Disposed", None, None],
]


# ----------------------------------------------------------------------------- reading the workbook
def test_the_workbook_is_read_and_what_is_not_needed_is_not_kept():
    rows = [*ROWS, [None] * 8, [None, "Dell", "Pro 14", None, None, None, None, None], ["ZT1001 ", "Dell", None, None, None, None, None, None]]
    p = connector.read_workbook(workbook(rows, lead_in=2))
    assert p.columns == HEADINGS and p.data_rows == 14  # the heading row is found below the lead-in; a blank row is no row
    by = {r["name"]: r for r in p.rows if not r.get("problem")}
    assert set(by) == {r[0] if isinstance(r[0], str) else "7700900001" for r in ROWS}
    assert by["7700900001"]["type"] == "SIM"  # a numeric cell is read as the text it shows
    assert by["ZT1001"] == {"name": "ZT1001", "type": "Dell", "sub_type": "Pro 14", "location": None, "status": "In Use",
                            "compliance": "Compliant", "assigned": True, "sheet_row": 4}
    # who an asset is with, and their job title, are not kept - only whether it is with someone
    assert not any("Example" in str(v) or "Engineer" in str(v) for r in p.rows for v in r.values())
    assert by["ZT1003"]["assigned"] is False
    problems = sorted(r["problem"] for r in p.rows if r.get("problem"))
    assert problems == ["no name in the Name column", "same name as row 4"]
    assert any("Job title" in w for w in p.warnings) and any("'With' column" in w for w in p.warnings)
    kept = connector.read_workbook(workbook(ROWS), keep_person=True)
    assert {r["name"]: r.get("assigned_to") for r in kept.rows}["ZT1001"] == "Sam Example"
    assert not any("Engineer" in str(v) for r in kept.rows for v in r.values())  # job titles never


def test_headings_are_matched_whatever_their_case_and_spacing_and_missing_ones_are_said():
    p = connector.read_workbook(workbook([["PC1", "HP"]], headings=["asset tag", "TYPE"]))
    assert [(r["name"], r["type"], r["location"]) for r in p.rows] == [("PC1", "HP", None)]
    assert any("no 'Location' column" in w for w in p.warnings)
    p = connector.read_workbook(workbook([["PC1", "HP", "ProDesk"]], headings=["Name", "Type", "Sub-Type"]))
    assert p.rows[0]["sub_type"] == "ProDesk"


def test_a_file_that_is_not_an_asset_list_is_refused_with_the_reason(monkeypatch):
    with pytest.raises(UploadRejected, match="not an Excel workbook"):
        connector.read_workbook(b"Name,Type\nZT1,Dell\n")
    import zipfile
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("readme.txt", "not a workbook")
    with pytest.raises(UploadRejected, match="could not be read as an Excel workbook"):
        connector.read_workbook(z.getvalue())
    with pytest.raises(UploadRejected, match="No sheet has both a 'Name' and a 'Type' column.*'Kit': Device, Model"):
        connector.read_workbook(workbook([["ZT1", "Pro 14"]], headings=["Device", "Model"], sheet="Kit"))
    with pytest.raises(UploadRejected, match=r"\.xlsx"):
        connector.AssetRegisterConnector.parse_upload("assets", "assets.xls", b"x", connector.AssetRegisterConfig())
    monkeypatch.setattr(connector, "MAX_ROWS", 3)
    with pytest.raises(UploadRejected, match="more than 3 rows"):
        connector.read_workbook(workbook(ROWS))
    monkeypatch.setattr(connector, "MAX_UNCOMPRESSED_BYTES", 100)
    with pytest.raises(UploadRejected, match="too large to read safely"):
        connector.read_workbook(workbook(ROWS[:2]))


def test_in_store_and_in_transit_come_from_the_location_and_failing_that_the_status():
    s = connector.stock_state
    assert s("Prospect House In Store › Store Room", None) == "in_store"
    assert s("In Transit Harrison House › To Harrison House", "In Store") == "in_transit"  # where it is wins
    assert s(None, "In Store") == "in_store" and s(None, " in  transit ") == "in_transit"
    assert s("Harrison House Data Centre › Comms", "In Store") == "in_store"
    assert s("Prospect House Disposed", None) is None and s(None, "In Use") is None and s(None, None) is None
    assert connector.location_group("Prospect House In Store › Store Room") == "Prospect House In Store"
    assert connector.location_group("Lockworks") == "Lockworks" and connector.location_group(None) is None


# ----------------------------------------------------------------------------- upload -> records
@pytest.fixture
def worker(monkeypatch):
    """Stand in for the collection worker: apply an upload as soon as it is queued."""
    from app.engines.collection import run_collection
    from app.worker import tasks
    queued: list[tuple] = []

    def apply_async(args=None, kwargs=None, **_):
        queued.append((args, kwargs))
        run_collection(uuid.UUID(args[0]), args[1], trigger=kwargs["trigger"], force_full=kwargs["force_full"])
    monkeypatch.setattr(tasks.collect, "apply_async", apply_async)
    return queued


def _create(client, **config) -> str:
    r = client.post("/api/integrations", json={"type_key": "asset_register", "name": "Assets", "config": config})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _upload(client, iid: str, content: bytes, name: str = "assets.xlsx"):
    return client.post(f"/api/integrations/{iid}/uploads", files={"file": (name, content, "application/octet-stream")})


def test_an_upload_takes_the_place_of_a_collection(client, worker):
    login(client)
    iid = _create(client)
    meta = next(t for t in client.get("/api/meta").json()["integration_types"] if t["type_key"] == "asset_register")
    assert meta["uploaded"] and meta["categories"][0]["uploaded"] and meta["secret_fields"] == []
    assert "verify_tls" not in meta["config_schema"]["properties"]  # a file has no TLS to verify
    sched = client.get(f"/api/integrations/{iid}").json()["schedules"][0]
    assert (sched["category"], sched["uploaded"], sched["enabled"], sched["next_run_at"]) == ("assets", True, False, None)
    # nothing to collect, schedule or switch on: its data arrives with a file
    assert client.post(f"/api/integrations/{iid}/collect", json={"category": "assets"}).status_code == 400
    assert client.post(f"/api/integrations/{iid}/collect", json={}).status_code == 400
    assert client.patch(f"/api/schedules/{sched['id']}", json={"enabled": True}).status_code == 400

    r = _upload(client, iid, workbook(ROWS), name="C:\\exports\\assets 2026-12-14.xlsx")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["upload"]["filename"] == "assets 2026-12-14.xlsx" and body["upload"]["row_count"] == 12
    assert "rows" not in body["upload"] and body["rows_with_a_problem"] == 0
    assert worker == [([iid, "assets"], {"force_full": True, "trigger": "upload"})]
    with session_scope() as s:
        run = s.execute(select(CollectionRun)).scalar_one()
        assert (run.trigger, run.status, run.source_reported_count, run.received_count, run.persisted_count) == ("upload", "success", 12, 12, 12)
        recs = {r.source_id: r for r in s.execute(select(SourceRecord)).scalars()}
        assert set(recs) == {"ZT1001", "ZT1002", "F2LXK1ABCD", "DMQ1234567", "7700900001", "HQ-APP-01", "ZT1003", "ZT1004",
                             "ZT1005", "F2LXK2WXYZ", "ZT1006", "ZT1007"}
        assert recs["ZT1002"].name == "zt1002" and recs["ZT1002"].asset_type is None and recs["ZT1002"].asset_id is None
        assert recs["ZT1003"].attributes == {"type": "Dell", "sub_type": "Pro 14", "location": "Prospect House In Store › Store Room",
                                             "location_group": "Prospect House In Store", "stock_state": "in_store",
                                             "status": "In Store", "compliance": None, "assigned": False}
        assert not any("Example" in str(r.attributes) for r in recs.values())  # names of people never reach the records
        audit_ = s.execute(select(AuditLog).where(AuditLog.action == "integration.upload")).scalar_one()
        assert audit_.after["rows_kept"] == 12 and audit_.after["filename"] == "assets 2026-12-14.xlsx"

    # the next export: one asset has gone, one is new. The asset that has gone is flagged, not deleted.
    r = _upload(client, iid, workbook([*ROWS[1:], ["ZT2000", "Dell", "Pro 14", None, None, None, None, None]]))
    assert r.status_code == 200, r.text
    with session_scope() as s:
        gone = s.execute(select(SourceRecord).where(SourceRecord.source_id == "ZT1001")).scalar_one()
        assert gone.missing_since is not None
        assert s.execute(select(SourceRecord).where(SourceRecord.source_id == "ZT2000")).scalar_one().missing_since is None
        ups = s.execute(select(IntegrationUpload).order_by(IntegrationUpload.uploaded_at)).scalars().all()
        assert [(u.superseded_at is None, u.rows is None) for u in ups] == [(False, True), (True, False)]  # old rows are not kept
    listed = client.get(f"/api/integrations/{iid}/uploads").json()
    assert [u["current"] for u in listed] == [True, False] and all("rows" not in u for u in listed)


def test_a_bad_upload_changes_nothing_and_only_an_administrator_may_upload(client, worker, instance):
    login(client)
    iid = _create(client)
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    before = len(worker)
    for content, status, said in ((b"not a workbook", 422, "not an Excel workbook"), (b"", 400, "empty"),
                                  (workbook([]), 422, "no rows that can be used"),
                                  (workbook([["A", "B"]], headings=["Device", "Model"]), 422, "No sheet has both")):
        r = _upload(client, iid, content)
        assert r.status_code == status and said in r.json()["detail"], r.text
    assert len(worker) == before
    with session_scope() as s:
        assert s.execute(select(IntegrationUpload)).scalar_one().superseded_at is None
        assert s.execute(text("select count(*) from source_records where missing_since is null")).scalar_one() == 12
    # an integration that is collected from an API does not take files
    assert _upload(client, str(instance), workbook(ROWS)).status_code == 400
    login(client, role="viewer")
    assert _upload(client, iid, workbook(ROWS)).status_code == 403
    assert client.get(f"/api/integrations/{iid}/uploads").status_code == 200


def test_rows_that_cannot_be_used_are_itemised_on_the_run_and_the_rest_is_stored(client, worker):
    login(client)
    iid = _create(client)
    r = _upload(client, iid, workbook([*ROWS[:3], [None, "Dell", None, None, None, None, None, None], ["ZT1001", "HP", None, None, None, None, None, None]]))
    assert r.status_code == 200 and r.json()["rows_with_a_problem"] == 2 and r.json()["upload"]["row_count"] == 3
    with session_scope() as s:
        run = s.execute(select(CollectionRun)).scalar_one()
        assert (run.status, run.source_reported_count, run.received_count, run.rejected_count, run.persisted_count) == ("partial", 5, 5, 2, 3)
        reasons = sorted(s.execute(text("select message from collection_errors where run_id = :r"), {"r": run.id}).scalars())
        assert reasons == ["row 5: no name in the Name column", "row 6: same name as row 2"]


def test_the_scheduler_never_re_reads_a_file_and_the_list_goes_stale_by_the_age_of_its_file(client, worker):
    from app.worker.scheduler import dispatch_due_collections
    login(client)
    iid = _create(client, expect_new_file_every_days=7)
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    with session_scope() as s:  # even if a schedule row were switched on by hand
        sched = s.execute(select(CollectionSchedule)).scalar_one()
        sched.enabled, sched.next_run_at = True, utcnow() - timedelta(hours=1)
    sent: list[tuple] = []
    dispatch_due_collections(utcnow(), lambda i, c, f: sent.append((i, c)))
    assert sent == []
    with session_scope() as s:
        assert s.execute(select(CollectionSchedule)).scalar_one().enabled is False

    def status(age: timedelta) -> tuple[str, str]:
        with session_scope() as s:
            run = s.execute(select(CollectionRun)).scalar_one()
            run.started_at = run.finished_at = utcnow() - age
            s.execute(text("update assurance_results set status = 'verified' where is_latest"))
        with session_scope() as s:
            assurance.freshness_sweep(s)
        with session_scope() as s:
            a = s.execute(select(AssuranceResult).where(AssuranceResult.is_latest.is_(True))).scalar_one()
            return a.status, " ".join(e.get("message", "") for e in a.exceptions or [])
    assert status(timedelta(days=6))[0] != "stale"  # the instance's 60-minute limit is not what applies
    st, why = status(timedelta(days=8))
    assert st == "stale" and "uploaded 8 days ago (a new one is expected every 7 days)" in why


# ----------------------------------------------------------------------------- comparison with Entra ID and Intune
def _platform(s, type_key: str, category: str, kind: str, devices: list[dict], finished=None) -> uuid.UUID:
    inst = IntegrationInstance(type_key=type_key, name=type_key, config={})
    s.add(inst)
    s.flush()
    run = CollectionRun(instance_id=inst.id, category=category, status="success", started_at=finished or utcnow(),
                        finished_at=finished or utcnow())
    s.add(run)
    s.flush()
    for n, d in enumerate(devices):
        s.add(SourceRecord(instance_id=inst.id, integration_type=type_key, category=category, kind=kind, source_id=f"{kind}-{n}",
                           name=d["name"], asset_type="other", identifiers=d.get("ids", {}), attributes=d.get("attrs", {}),
                           content_hash="x", last_seen_run_id=run.id))
    return inst.id


INTUNE = [
    {"name": "ZT1001.corp.example", "ids": {"serial_number": "5CG0000001", "entra_device_id": "e-1001"}, "attrs": {"os_name": "Windows", "model": "Pro 14"}},
    {"name": "Sam's iPhone", "ids": {"serial_number": "f2lxk1abcd", "entra_device_id": "e-iphone"}, "attrs": {"os_name": "iOS"}},
    {"name": "ZT1003", "ids": {"serial_number": "5CG0000003", "entra_device_id": "e-1003"}},   # its asset is in store
    {"name": "ZT9999", "ids": {"serial_number": "5CG0009999", "entra_device_id": "e-9999"}},   # not in the asset list
    {"name": "LAPTOP-X", "ids": {"serial_number": "5CG0000042"}},                               # no Entra link, same name there
    {"name": "ZT1001", "ids": {"serial_number": "5CG0000001", "entra_device_id": "e-1001-old"}},  # a second entry of ZT1001
]
ENTRA = [
    {"name": "ZT1001", "ids": {"entra_device_id": "e-1001"}},
    {"name": "iPhone", "ids": {"entra_device_id": "e-iphone"}},       # joined to its asset through Intune
    {"name": "ZT1002", "ids": {"entra_device_id": "e-1002"}},        # in the asset list (as "zt1002"), not in Intune
    {"name": "ZT1003", "ids": {"entra_device_id": "e-1003"}},
    {"name": "ZT9999", "ids": {"entra_device_id": "e-9999"}},
    {"name": "HQ-APP-01", "ids": {"entra_device_id": "e-srv"}},      # a server: its asset type is left out
    {"name": "DESKTOP-ABC", "ids": {"entra_device_id": "e-abc"}, "attrs": {"os_name": "Windows", "account_enabled": True}},
    {"name": "laptop-x.corp.example", "ids": {"entra_device_id": "e-x"}},
]


def _rows(client, **params) -> tuple[dict[str, tuple], dict]:
    r = client.get("/api/asset-register/comparison", params={"page_size": 200, **params})
    assert r.status_code == 200, r.text
    body = r.json()
    return {i["name"]: (i["in_assets"], i["in_entra"], i["in_intune"]) for i in body["items"]}, body


def test_only_devices_missing_somewhere_are_listed_with_what_each_source_holds(client, worker):
    login(client)
    iid = _create(client)
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    with session_scope() as s:
        _platform(s, "microsoft_intune", "managed_devices", "managed_device", INTUNE)
        _platform(s, "microsoft_entra", "devices", "directory_device", ENTRA)
    rows, body = _rows(client)
    assert rows == {
        "zt1002": (True, True, False),          # in the list and Entra ID, not in Intune
        "DMQ1234567": (True, False, False),     # an Apple asset that neither platform holds
        "ZT9999": (False, True, True),          # managed, not in the asset list
        "DESKTOP-ABC": (False, True, False),    # only in Entra ID
        "LAPTOP-X": (False, True, True),        # one device: joined across the two platforms by its name
        "ZT1006": (True, False, False),         # "In Store" by its status, but no location: it is compared
    }
    # not listed: ZT1001 and the iPhone (in all three - the iPhone by its serial number, whatever it is
    # called), the SIM and the server (types left out), and everything with a location - with the Intune
    # and Entra ID entries that match them
    summary = body["summary"]
    assert (summary["in_all_three"], summary["listed"], summary["left_out_by_type"], summary["left_out_by_location"]) == (2, 6, 2, 5)
    assert (summary["missing_from_assets"], summary["missing_from_entra"], summary["missing_from_intune"]) == (3, 2, 4)
    assert summary["assets_compared"] == 5 and summary["blocked"] is None
    assert {k: v["state"] for k, v in summary["sources"].items()} == {"assets": "ok", "entra": "ok", "intune": "ok"}
    assert summary["sources"]["assets"]["upload"]["filename"] == "assets.xlsx"
    by_name = {i["name"]: i for i in body["items"]}
    assert by_name["zt1002"]["missing_from"] == "Intune" and by_name["zt1002"]["asset_type"] == "Lenovo"
    assert by_name["ZT9999"]["serial_number"] == "5CG0009999" and by_name["DESKTOP-ABC"]["os"] == "Windows"
    # narrowing, searching, ordering and the spreadsheet
    assert set(_rows(client, missing="intune")[0]) == {"zt1002", "DMQ1234567", "DESKTOP-ABC", "ZT1006"}
    assert set(_rows(client, missing="assets,entra")[0]) == {"DMQ1234567", "ZT9999", "DESKTOP-ABC", "LAPTOP-X", "ZT1006"}
    assert set(_rows(client, q="lenovo")[0]) == {"zt1002"} and set(_rows(client, asset_type="apple")[0]) == {"DMQ1234567"}
    assert list(_rows(client, sort="-missing_count")[0])[0] in ("DMQ1234567", "DESKTOP-ABC", "ZT1006")
    assert client.get("/api/asset-register/comparison", params={"missing": "everything"}).status_code == 400
    csv = client.get("/api/asset-register/comparison", params={"format": "csv"}).text.splitlines()
    assert csv[0].startswith("name,in_assets,in_entra,in_intune,missing_from") and len(csv) == 7

    # the administrator's settings decide what is left out
    client.patch(f"/api/integrations/{iid}", json={"config": {"compare_excluded_types": ["SIM"], "compare_exclude_with_location": False}})
    rows, body = _rows(client)
    assert rows["HQ-APP-01"] == (True, True, False) and rows["ZT1004"] == (True, False, False) and "ZT1003" not in rows
    assert body["summary"]["left_out_by_location"] == 0 and body["summary"]["left_out_by_type"] == 1


def test_a_device_can_be_exempted_from_the_comparison_until_a_date(client, worker):
    from app.models import Exclusion
    login(client)
    iid = _create(client)
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    with session_scope() as s:
        _platform(s, "microsoft_intune", "managed_devices", "managed_device", INTUNE)
        _platform(s, "microsoft_entra", "devices", "directory_device", ENTRA)
    rows, body = _rows(client)
    assert set(rows) == {"zt1002", "DMQ1234567", "ZT9999", "DESKTOP-ABC", "LAPTOP-X", "ZT1006"} and body["summary"]["exempt_hidden"] == 0
    by_name = {i["name"]: i for i in body["items"]}
    assert all("_refs" not in i and i["exempt"] is False for i in body["items"])
    # an asset the platforms do not hold yet, and a managed device nobody has put in the list yet
    until = utcnow() + timedelta(days=30)
    r = client.post("/api/exemptions", json={"scopes": ["asset_comparison"], "reason": "Ordered, not yet delivered",
                                             "record_ids": [by_name["DMQ1234567"]["record_id"], by_name["ZT9999"]["record_id"]],
                                             "expires_at": until.isoformat()})
    assert r.status_code == 200 and r.json()["created"] == 2, r.text
    rows, body = _rows(client)
    assert set(rows) == {"zt1002", "DESKTOP-ABC", "LAPTOP-X", "ZT1006"}
    summary = body["summary"]
    assert (summary["listed"], summary["exempt_hidden"]) == (4, 2)
    assert (summary["missing_from_assets"], summary["missing_from_entra"], summary["missing_from_intune"]) == (2, 1, 3)
    shown = client.get("/api/asset-register/comparison", params={"exempt": "true", "page_size": 200}).json()["items"]
    assert sorted((i["name"], i["exempt_reason"], i["exempt_device_only"]) for i in shown) == [
        ("DMQ1234567", "Ordered, not yet delivered", True), ("ZT9999", "Ordered, not yet delivered", True)]
    assert all(i["exempt_until"].startswith(until.isoformat()[:16]) for i in shown)
    # an exclusion made under Policies that covers the device as a whole applies here too
    assert client.post("/api/exclusions", json={"kind": "retired", "name_pattern": "desktop-*", "reason": "Old kiosk",
                                                "owner_name": "IT"}).status_code == 200
    assert set(_rows(client)[0]) == {"zt1002", "LAPTOP-X", "ZT1006"}
    shown = client.get("/api/asset-register/comparison", params={"exempt": "true", "page_size": 200}).json()["items"]
    assert next(i for i in shown if i["name"] == "DESKTOP-ABC")["exempt_device_only"] is False  # not ended from its row
    assert "exempt_until" in client.get("/api/asset-register/comparison", params={"exempt": "true", "format": "csv"}).text.splitlines()[0]
    # an endpoint-protection exemption cannot name an asset, and the comparison's cannot be mixed with one
    assert client.post("/api/exemptions", json={"scopes": ["trend_components"], "reason": "wrong list", "expires_at": until.isoformat(),
                                                "record_ids": [by_name["zt1002"]["record_id"]]}).status_code == 400
    # when the date has passed the device is listed again
    with session_scope() as s:
        for ex in s.execute(select(Exclusion).where(Exclusion.source_record_id.is_not(None))).scalars():
            ex.expires_at = utcnow() - timedelta(minutes=1)
    rows, body = _rows(client)
    assert {"DMQ1234567", "ZT9999"} <= set(rows) and body["summary"]["exempt_hidden"] == 1


def test_a_source_that_has_not_been_read_is_not_known_and_nothing_is_called_missing_from_it(client, worker):
    login(client)
    # no asset list yet: nothing to compare
    with session_scope() as s:
        intune_id = _platform(s, "microsoft_intune", "managed_devices", "managed_device", INTUNE)
    rows, body = _rows(client)
    assert rows == {} and body["summary"]["blocked"]["source"] == "assets"
    assert body["summary"]["sources"]["assets"]["state"] == "not_configured" and not body["summary"]["sources"]["assets"]["known"]
    iid = _create(client)
    rows, body = _rows(client)
    assert rows == {} and body["summary"]["sources"]["assets"]["state"] == "never"
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    # Entra ID is not connected: its answer is "not known" for every device - never present, never missing
    rows, body = _rows(client)
    assert rows == {"zt1002": (True, None, False), "DMQ1234567": (True, None, False), "ZT9999": (False, None, True),
                    "LAPTOP-X": (False, None, True), "ZT1006": (True, None, False)}
    assert body["summary"]["sources"]["entra"]["known"] is False and body["summary"]["missing_from_entra"] == 0
    # Intune stops being readable: without the serial numbers it holds, Apple assets could not be matched,
    # so nothing at all is asserted
    with session_scope() as s:
        s.get(IntegrationInstance, intune_id).enabled = False
        _platform(s, "microsoft_entra", "devices", "directory_device", ENTRA)
    rows, body = _rows(client)
    assert rows == {} and body["summary"]["blocked"]["source"] == "intune" and "serial number" in body["summary"]["blocked"]["reason"]


def test_an_old_asset_list_is_still_compared_and_said_to_be_stale(client, worker):
    login(client)
    iid = _create(client, expect_new_file_every_days=7)
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    with session_scope() as s:
        _platform(s, "microsoft_intune", "managed_devices", "managed_device", INTUNE)
        run = s.execute(select(CollectionRun).where(CollectionRun.instance_id == uuid.UUID(iid))).scalar_one()
        run.started_at = run.finished_at = utcnow() - timedelta(days=9)
        s.execute(select(IntegrationUpload)).scalar_one().uploaded_at = utcnow() - timedelta(days=9)
    asset_register.reset_cache()
    rows, body = _rows(client)
    src = body["summary"]["sources"]["assets"]
    assert rows and src["state"] == "stale" and src["known"] and src["upload"]["age_days"] == 9
    assert "uploaded 9 days ago (a new one is expected every 7 days)" in src["explanation"]


# ----------------------------------------------------------------------------- in store and in transit
def test_stock_is_counted_by_type_and_sub_type_against_where_it_is(client, worker):
    login(client)
    assert client.get("/api/asset-register/stock").json()["grand_total"] == 0
    iid = _create(client)
    assert _upload(client, iid, workbook(ROWS)).status_code == 200
    p = client.get("/api/asset-register/stock").json()
    cols = [(c["state"], c["label"]) for c in p["columns"]]
    assert cols == [("in_store", "Harrison House In Store"), ("in_store", "Prospect House In Store"), ("in_store", "No location given"),
                    ("in_transit", "In Transit Harrison House")]
    key = {c["label"]: c["key"] for c in p["columns"]}
    types = {t["type"]: t for t in p["types"]}
    assert list(types) == ["Apple", "Dell", "Lenovo"]
    assert types["Dell"]["total"] == 3 and types["Dell"]["counts"] == {key["Prospect House In Store"]: 2, key["No location given"]: 1}
    assert [(x["sub_type"], x["total"]) for x in types["Dell"]["sub_types"]] == [("Pro 14", 2), (None, 1)]
    assert types["Lenovo"]["counts"] == {key["In Transit Harrison House"]: 1}
    assert p["totals"] == {key["Harrison House In Store"]: 1, key["Prospect House In Store"]: 2, key["No location given"]: 1,
                           key["In Transit Harrison House"]: 1}
    assert p["grand_total"] == 5 and [(x["key"], x["total"]) for x in p["states"]] == [("in_store", 4), ("in_transit", 1)]
    assert p["source"]["upload"]["rows"] == 12
    # what is in use, disposed or in a comms room is not stock
    items = client.get("/api/asset-register/stock/items").json()
    assert items["total"] == 5 and [i["name"] for i in items["items"]] == ["F2LXK2WXYZ", "ZT1003", "ZT1004", "ZT1006", "ZT1005"]

    def names(**params):
        return [i["name"] for i in client.get("/api/asset-register/stock/items", params=params).json()["items"]]
    assert names(column=key["Prospect House In Store"]) == ["ZT1003", "ZT1004"]
    assert names(asset_type="Dell", sub_type="") == ["ZT1006"] and names(asset_type="Dell") == ["ZT1003", "ZT1004", "ZT1006"]
    assert names(state="in_transit") == ["ZT1005"]
    assert client.get("/api/asset-register/stock/items", params={"state": "lost"}).status_code == 400
    assert client.get("/api/asset-register/stock/items", params={"format": "csv"}).text.splitlines()[0] == "name,type,sub_type,location,stock_state,status,compliance"
