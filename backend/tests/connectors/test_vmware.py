"""VMware vCenter connector tests.

No vCenter simulator is available in CI, so the pyVmomi I/O class (``VSphereSession``) is
replaced with a fake that returns duck-typed objects shaped like vim25 data objects. All
names are synthetic.
"""
from __future__ import annotations

import json
import ssl
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.integrations.base import (
    AuthenticationFailed,
    CapabilityUnsupported,
    ConnectionFailed,
    DestinationNotAllowed,
    PermissionDenied,
    UpstreamError,
)
from app.integrations.connectors import vmware as vm
from app.integrations.connectors.vmware import VMwareVCenterConnector, _map_error

NOW = datetime(2026, 1, 31, 9, 0, tzinfo=UTC)


def mo(moid):
    return NS(_moId=moid)


def make_cert(not_after: datetime) -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "esx01.corp.example")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(not_after - timedelta(days=365)).not_valid_after(not_after)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


def host_props(**over):
    pnics = [NS(key="key-vim.host.PhysicalNic-vmnic0", device="vmnic0", mac="00:11:22:33:44:01", driver="ixgben",
                linkSpeed=NS(speedMb=10000, duplex=True)),
             NS(key="key-vim.host.PhysicalNic-vmnic1", device="vmnic1", mac="00:11:22:33:44:02", driver="ixgben",
                linkSpeed=None),
             NS(key="key-vim.host.PhysicalNic-vmnic2", device="vmnic2", mac="00:11:22:33:44:03", driver="ixgben",
                linkSpeed=None)]
    p = {
        "name": "esx01.corp.example", "parent": mo("domain-c7"),
        "runtime.connectionState": "connected", "runtime.powerState": "poweredOn",
        "runtime.inMaintenanceMode": False, "runtime.bootTime": NOW - timedelta(days=30),
        "runtime.healthSystemRuntime": NS(
            systemHealthInfo=NS(numericSensorInfo=[NS(name="Fan 1", healthState=NS(key="green")),
                                                   NS(name="PSU 2", healthState=NS(key="red"))]),
            hardwareStatusInfo=NS(memoryStatusInfo=[NS(name="DIMM A1", status=NS(key="Yellow"))],
                                  cpuStatusInfo=[], storageStatusInfo=None)),
        "summary.overallStatus": "yellow",
        "summary.quickStats": NS(overallCpuUsage=12000, overallMemoryUsage=196608, uptime=2592000),
        "summary.hardware": NS(vendor="Example Inc.", model="Example R750", cpuModel="Example CPU", cpuMhz=2500,
                               numCpuCores=32, memorySize=256 * 1024**3, uuid="4c4c4544-0000-1000-8000-aaaaaaaaaaaa",
                               otherIdentifyingInfo=[NS(identifierType=NS(key="ServiceTag"), identifierValue="SVCTAG1")]),
        "summary.config.product": NS(version="8.0.3", build="24022510", fullName="VMware ESXi 8.0.3 build-24022510"),
        "hardware.systemInfo": NS(serialNumber="To be filled by O.E.M."),
        "config.certificate": list(make_cert(NOW + timedelta(days=100))),
        "config.network.pnic": pnics,
        "config.network.vswitch": [NS(name="vSwitch0", mtu=1500, numPorts=128,
                                      pnic=["key-vim.host.PhysicalNic-vmnic0", "key-vim.host.PhysicalNic-vmnic1"])],
        "config.network.proxySwitch": [],
        "config.multipathState": NS(path=[NS(name="p1", pathState="active"), NS(name="p2", pathState="dead")]),
        "triggeredAlarmState": [NS(overallStatus="red"), NS(overallStatus="yellow")],
    }
    p.update(over)
    return p


def vm_props(**over):
    p = {
        "name": "example-app-01", "config.uuid": "4210aaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "config.instanceUuid": "5010aaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "config.template": False,
        "config.version": "vmx-19", "config.guestFullName": "Microsoft Windows Server 2022 (64-bit)",
        "config.hardware.numCPU": 4, "config.hardware.memoryMB": 8192, "runtime.powerState": "poweredOn",
        "runtime.connectionState": "connected", "runtime.host": mo("host-12"),
        "runtime.consolidationNeeded": False, "runtime.bootTime": NOW - timedelta(days=3),
        "runtime.maxCpuUsage": 10000, "guest.toolsStatus": "toolsOk", "guest.toolsRunningStatus": "guestToolsRunning",
        "guest.toolsVersionStatus2": "guestToolsCurrent", "guest.toolsVersion": "12389",
        "guest.hostName": "example-app-01.corp.example", "guest.ipAddress": "10.0.0.20",
        "guest.net": [NS(macAddress="00:50:56:aa:bb:cc")],
        "guest.disk": [NS(diskPath="C:\\", capacity=100 * 1024**3, freeSpace=40 * 1024**3),
                       NS(diskPath="D:\\", capacity=200 * 1024**3, freeSpace=8 * 1024**3)],
        "guest.guestFullName": None,
        "summary.quickStats": NS(overallCpuUsage=2500, guestMemoryUsage=4096),
        "summary.overallStatus": "green", "summary.storage": NS(committed=5, uncommitted=6),
        "snapshot": NS(rootSnapshotList=[NS(createTime=NOW - timedelta(days=9), childSnapshotList=[
            NS(createTime=NOW - timedelta(days=2), childSnapshotList=[])])]),
        "layoutEx.file": [NS(name="[ds] vm/vm-000001-sesparse.vmdk", size=1000), NS(name="[ds] vm/vm-flat.vmdk", size=9999),
                          NS(name="[ds] vm/vm-Snapshot1.vmsn", size=24)],
        "triggeredAlarmState": [],
    }
    p.update(over)
    return p


class FakeSession:
    instances: list[FakeSession] = []
    fail_connect: BaseException | None = None
    data: dict[str, list] = {}
    alarm_states: list = []
    vsan: tuple | None = None
    missing: list[str] = []

    def __init__(self, host, port, username, password, ssl_context, timeout):
        self.host, self.username, self.password, self.ctx = host, username, password, ssl_context
        self.connected = False
        self.requested: list[tuple[str, list[str]]] = []
        FakeSession.instances.append(self)

    def connect(self):
        if FakeSession.fail_connect:
            raise FakeSession.fail_connect
        self.connected = True

    def disconnect(self):
        self.connected = False

    def about(self):
        return NS(apiType="VirtualCenter", version="8.0.3", build="24022515", instanceUuid="vc-uuid-test",
                  fullName="VMware vCenter Server 8.0.3")

    def missing_privileges(self, privs):
        return list(FakeSession.missing)

    def retrieve(self, type_name, props):
        self.requested.append((type_name, props))
        rows = FakeSession.data.get(type_name, [])
        return rows, len(rows)

    def names_of(self, objs, prop="name"):
        return {o._moId: f"{prop}:{o._moId}" for o in objs}

    def root_alarm_states(self):
        return FakeSession.alarm_states

    def datacenter_of(self, obj):
        return ("datacenter-2", "Example DC")

    def vsan_query(self, cluster):
        if isinstance(FakeSession.vsan, BaseException):
            raise FakeSession.vsan
        return FakeSession.vsan


@pytest.fixture
def conn(monkeypatch):
    FakeSession.instances, FakeSession.fail_connect, FakeSession.data = [], None, {}
    FakeSession.alarm_states, FakeSession.vsan, FakeSession.missing = [], None, []
    monkeypatch.setattr(VMwareVCenterConnector, "session_factory", FakeSession)
    monkeypatch.setattr(VMwareVCenterConnector, "_guard", lambda self: None)
    cfg = VMwareVCenterConnector.config_model(host="vc01.corp.example", username="svc-opsiq-test@vsphere.local")
    return VMwareVCenterConnector(cfg, {"password": "x"}, http=None)


# ----------------------------------------------------------------------------- auth / errors
async def test_auth_failure_and_error_mapping(conn):
    class InvalidLogin(Exception):
        msg = "Cannot complete login due to an incorrect user name or password."

    FakeSession.fail_connect = InvalidLogin()
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()
    res = await conn.test_connection()
    assert res.connection_ok and res.auth_ok is False

    FakeSession.fail_connect = ConnectionRefusedError("refused")
    with pytest.raises(ConnectionFailed):
        await conn.authenticate()
    res = await conn.test_connection()
    assert res.connection_ok is False

    class NoPermission(Exception):
        privilegeId = "System.View"

    assert isinstance(_map_error(NoPermission()), PermissionDenied)
    assert isinstance(_map_error(ssl.SSLError("bad cert")), ConnectionFailed)
    assert isinstance(_map_error(RuntimeError("boom")), UpstreamError)


async def test_destination_guard_blocks_unsafe_host(monkeypatch):
    monkeypatch.setattr(VMwareVCenterConnector, "session_factory", FakeSession)
    cfg = VMwareVCenterConnector.config_model(host="127.0.0.1", username="u")
    c = VMwareVCenterConnector(cfg, {"password": "x"}, http=None)
    with pytest.raises(DestinationNotAllowed):
        await c.authenticate()
    assert c._session is None


async def test_test_connection_reports_missing_privileges_and_closes(conn):
    FakeSession.missing = ["System.View"]
    res = await conn.test_connection()
    assert res.auth_ok and res.permissions_ok is False and res.missing_permissions == ["System.View"]
    assert "8.0.3" in res.product_version
    session = FakeSession.instances[-1]
    assert session.password == "x" and session.connected
    await conn.close()
    assert not session.connected and conn._session is None


async def test_tls_context_verifies_by_default(conn):
    ctx = conn._ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


# ----------------------------------------------------------------------------- hosts
async def test_hosts(conn, monkeypatch):
    FakeSession.data = {"HostSystem": [(mo("host-12"), host_props()),
                                       (mo("host-13"), host_props(**{
                                           "name": "esx02.corp.example", "runtime.connectionState": "notResponding",
                                           "runtime.healthSystemRuntime": None, "config.network.pnic": None,
                                           "config.multipathState": None, "config.certificate": None,
                                           "summary.quickStats": None, "triggeredAlarmState": None})),
                                       (NS(), host_props())]}
    res = await conn.collect("hosts", None, True)
    assert res.source_reported_count == 3 and len(res.records) == 2 and len(res.rejected) == 1
    h = res.records[0]
    assert h.kind == "esxi_host" and h.asset_type == "vmware_host" and h.source_id == "host-12"
    assert h.identifiers == {"serial_number": "SVCTAG1", "hardware_uuid": "4c4c4544-0000-1000-8000-aaaaaaaaaaaa",
                             "hostname": "esx01", "fqdn": "esx01.corp.example", "vmware_moref": "host-12"}
    a = h.attributes
    assert a["connection_state"] == "connected" and a["esxi_version"] == "8.0.3" and a["esxi_build"] == "24022510"
    assert a["cpu_usage_pct"] == 15.0 and a["memory_usage_pct"] == 75.0
    assert a["hardware_status"] == "red" and a["sensor_critical_count"] == 1 and a["sensor_warning_count"] == 1
    assert a["sensor_faults"] == ["PSU 2", "DIMM A1"]
    assert a["pnic_count"] == 3 and a["pnic_up_count"] == 1
    assert a["pnic_in_use_count"] == 2 and a["pnic_in_use_up_count"] == 1
    assert a["storage_path_count"] == 2 and a["storage_path_dead_count"] == 1
    assert a["certificate_expires_at"] == "2026-05-11T09:00:00Z"
    assert a["alarm_critical_count"] == 1 and a["alarm_warning_count"] == 1
    assert a["cluster_moref"] == "domain-c7" and h.relationships == [("member_of", "cluster", "domain-c7")]
    assert {m.metric for m in res.metrics if m.source_id == "host-12"} == {"cpu_usage_pct", "memory_usage_pct"}
    # host that reports nothing: unknowns stay None, never a healthy default
    b = res.records[1].attributes
    assert b["hardware_status"] is None and b["pnic_in_use_up_count"] is None
    assert b["storage_path_dead_count"] is None and b["certificate_expires_at"] is None and b["cpu_usage_pct"] is None


# ----------------------------------------------------------------------------- vms
async def test_vms(conn):
    FakeSession.data = {"VirtualMachine": [
        (mo("vm-101"), vm_props()),
        (mo("vm-102"), vm_props(**{"name": "example-off", "runtime.powerState": "poweredOff", "snapshot": None,
                                   "guest.disk": None, "guest.hostName": None, "guest.net": None,
                                   "guest.toolsStatus": "toolsNotRunning",
                                   "config.instanceUuid": "5010aaaa-0000-0000-0000-000000000002"})),
        (mo("vm-103"), vm_props(**{"name": "example-template", "config.template": True,
                                   "runtime.powerState": "poweredOff"})),
    ]}
    res = await conn.collect("vms", None, True)
    assert res.source_reported_count == 3 and len(res.records) == 3
    on, off, tmpl = res.records
    assert on.asset_type == "virtual_machine"
    assert on.identifiers == {
        "vmware_instance_uuid": "5010aaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "vmware_bios_uuid": "4210aaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "vmware_moref": "vm-101",
        "vm_name": on.name, "hostname": "example-app-01", "fqdn": "example-app-01.corp.example", "mac_address": "00:50:56:aa:bb:cc"}
    a = on.attributes
    assert a["tools_status"] == "toolsOk" and a["snapshot_count"] == 2
    assert a["snapshot_oldest_at"] == "2026-01-22T09:00:00Z" and a["snapshot_size_bytes"] == 1024
    assert a["guest_disk_min_free_pct"] == 4.0 and len(a["guest_disks"]) == 2
    assert a["cpu_usage_pct"] == 25.0 and a["memory_usage_pct"] == 50.0
    assert on.relationships == [("runs_on", "esxi_host", "host-12")]
    # powered off: no utilisation, no snapshot/disk data; hostname anchor omitted (VM name is not a hostname)
    assert off.attributes["cpu_usage_pct"] is None and off.attributes["snapshot_oldest_at"] is None
    assert off.attributes["guest_disk_min_free_pct"] is None and off.attributes["snapshot_size_bytes"] is None
    assert "hostname" not in off.identifiers and off.asset_type == "virtual_machine"
    # templates are records but not assets
    assert tmpl.asset_type is None and tmpl.identifiers == {} and tmpl.attributes["is_template"] is True
    assert all(m.source_id == "vm-101" for m in res.metrics)


def test_vm_custom_attributes_are_collected_by_name():
    """vCenter custom attributes come back as (key, value) pairs plus a separate key -> name list."""
    from app.integrations.connectors.vmware import VM_PROPS, normalise_vm
    assert {"customValue", "availableField"} <= set(VM_PROPS)
    fields = [NS(key=101, name="Backup Priority"), NS(key=102, name="trend required"), NS(key=103, name="TNR Reason"),
              NS(key=104, name="Owner")]
    rec, _ = normalise_vm(mo("vm-900"), vm_props(availableField=fields, customValue=[
        NS(key=101, value="Gold "), NS(key=102, value="No"), NS(key=103, value="Appliance - vendor managed"),
        NS(key=104, value="Finance"), NS(key=999, value="orphan value"), NS(key=104, value="")]))
    a = rec.attributes
    assert (a["backup_priority"], a["trend_required"], a["tnr_reason"]) == ("Gold", "No", "Appliance - vendor managed")
    assert a["custom_attributes"] == {"Backup Priority": "Gold", "trend required": "No",
                                      "TNR Reason": "Appliance - vendor managed", "Owner": "Finance"}
    bare, _ = normalise_vm(mo("vm-901"), vm_props(availableField=fields, customValue=[]))  # defined but not set on this VM
    assert bare.attributes["backup_priority"] is None and bare.attributes["custom_attributes"] is None
    none, _ = normalise_vm(mo("vm-902"), vm_props())
    assert none.attributes["trend_required"] is None and none.attributes["tnr_reason"] is None


async def test_vm_snapshot_sizes_can_be_disabled(conn):
    conn.config.collect_snapshot_sizes = False
    FakeSession.data = {"VirtualMachine": []}
    await conn.collect("vms", None, True)
    assert "layoutEx.file" not in FakeSession.instances[-1].requested[-1][1]


# ----------------------------------------------------------------------------- storage / clusters / network
async def test_datastores(conn):
    FakeSession.data = {"Datastore": [(mo("datastore-9"), {
        "name": "example-ds-01", "overallStatus": "green", "triggeredAlarmState": [],
        "summary": NS(type="VMFS", accessible=True, maintenanceMode="normal", multipleHostAccess=True,
                      capacity=1000, freeSpace=80, uncommitted=10, name="example-ds-01"),
        "host": [NS(key=mo("host-12"), mountInfo=NS(accessible=True, mounted=True)),
                 NS(key=mo("host-13"), mountInfo=NS(accessible=False, mounted=True))]})]}
    res = await conn.collect("datastores", None, True)
    d = res.records[0]
    assert d.attributes["free_pct"] == 8.0 and d.attributes["used_pct"] == 92.0
    assert d.attributes["accessible"] is True and d.attributes["host_inaccessible_count"] == 1
    assert ("mounted_on", "esxi_host", "host-13") in d.relationships
    assert {m.metric for m in res.metrics} == {"used_pct", "free_bytes"}


async def test_clusters(conn):
    FakeSession.data = {"ClusterComputeResource": [(mo("domain-c7"), {
        "name": "Example Cluster", "overallStatus": "green", "triggeredAlarmState": [], "host": [],
        "summary": NS(numHosts=4, numEffectiveHosts=3, totalCpu=100, effectiveCpu=75, totalMemory=1, effectiveMemory=1,
                      currentFailoverLevel=1, currentBalance=None, targetBalance=None,
                      usageSummary=NS(cpuDemandMhz=50, totalCpuCapacityMhz=200, memDemandMB=90, totalMemCapacityMB=100)),
        "configurationEx": NS(dasConfig=NS(enabled=True, hostMonitoring="enabled", admissionControlEnabled=False),
                              drsConfig=NS(enabled=True, defaultVmBehavior="fullyAutomated"),
                              vsanConfigInfo=NS(enabled=False))})]}
    res = await conn.collect("clusters", None, True)
    a = res.records[0].attributes
    assert a["ha_enabled"] is True and a["ha_admission_control_enabled"] is False and a["drs_enabled"] is True
    assert a["hosts_unavailable_count"] == 1 and a["cpu_demand_pct"] == 25.0 and a["memory_demand_pct"] == 90.0
    assert a["vsan_enabled"] is False and a["datacenter_name"] == "Example DC"
    assert res.records[0].relationships == [("member_of", "datacenter", "datacenter-2")]


async def test_networks_unused_nics_flagged_not_in_use(conn):
    FakeSession.data = {
        "HostSystem": [(mo("host-12"), host_props()),
                       (mo("host-13"), {"name": "esx02.corp.example", "config.network.pnic": None})],
        "DistributedVirtualSwitch": [(mo("dvs-30"), {
            "name": "Example DVS", "overallStatus": "green", "triggeredAlarmState": [],
            "summary": NS(productInfo=NS(version="8.0.0"), numPorts=64, numHosts=2),
            "runtime": NS(hostMemberRuntime=[NS(status="up"), NS(status="down")])})],
    }
    res = await conn.collect("networks", None, True)
    by = {r.source_id: r for r in res.records}
    assert by["host-12:vmnic0"].attributes["link_up"] is True and by["host-12:vmnic0"].attributes["in_use"] is True
    assert by["host-12:vmnic1"].attributes["link_up"] is False and by["host-12:vmnic1"].attributes["in_use"] is True
    assert by["host-12:vmnic2"].attributes["in_use"] is False  # unused NIC: check applicability excludes it
    sw = by["host-12:vSwitch0"].attributes
    assert sw["uplink_count"] == 2 and sw["uplink_up_count"] == 1 and sw["uplinks"] == ["vmnic0", "vmnic1"]
    assert by["dvs-30"].attributes["host_member_down_count"] == 1
    assert len(res.skipped) == 1 and "unavailable" in res.skipped[0].reason


async def test_alarms(conn):
    FakeSession.alarm_states = [
        NS(key="alarm-55.host-12", alarm=mo("alarm-55"), entity=mo("host-12"), overallStatus="red",
           time=NOW, acknowledged=False),
        NS(key=None, alarm=mo("alarm-56"), entity=mo("vm-1"), overallStatus="yellow", time=NOW, acknowledged=True),
    ]
    res = await conn.collect("alarms", None, True)
    assert res.source_reported_count == 2 and len(res.records) == 1 and len(res.rejected) == 1
    a = res.records[0]
    assert a.source_id == "alarm-55.host-12" and a.name == "info.name:alarm-55 on name:host-12"
    assert a.attributes["severity"] == "red" and a.attributes["status"] == "active"
    assert a.attributes["triggered_at"] == "2026-01-31T09:00:00Z"


# ----------------------------------------------------------------------------- vSAN
def _cluster(vsan: bool):
    return (mo("domain-c7"), {"name": "Example vSAN", "configurationEx": NS(vsanConfigInfo=NS(enabled=vsan))})


async def test_vsan_unsupported_when_no_vsan_cluster(conn):
    FakeSession.data = {"ClusterComputeResource": [_cluster(False)]}
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("vsan", None, True)
    caps = {c.key: c for c in await conn.discover_capabilities()}
    assert caps["vsan"].status == "unsupported" and caps["hosts"].status == "supported"


async def test_vsan_health(conn):
    FakeSession.data = {"ClusterComputeResource": [_cluster(True)]}
    summary = NS(overallHealth="yellow", overallHealthDescription="Example", timestamp=NOW, groups=[
        NS(groupId="com.vmware.vsan.health.test.network", groupName="Network", groupHealth="green", groupTests=[
            NS(testId="com.vmware.vsan.health.test.hostdisconnected", testName="Hosts disconnected",
               testHealth="green", testShortDescription="")]),
        NS(groupId="com.vmware.vsan.health.test.data", groupName="Data", groupHealth="yellow", groupTests=[
            NS(testId="com.vmware.vsan.health.test.objecthealth", testName="vSAN object health", testHealth="yellow",
               testShortDescription="Reduced availability")]),
    ])
    FakeSession.vsan = (summary, NS(totalCapacityB=1000, freeCapacityB=250), None)
    res = await conn.collect("vsan", None, True)
    kinds = [r.kind for r in res.records]
    assert kinds.count("vsan_cluster") == 1 and kinds.count("vsan_health_group") == 2
    assert kinds.count("vsan_health_test") == 2
    c = res.records[0].attributes
    assert c["overall_health"] == "yellow" and c["capacity_used_pct"] == 75.0
    assert c["resync_object_count"] is None and res.warnings  # resync unavailable => unknown + warning
    tests = {r.attributes["test_id"]: r.attributes["health"] for r in res.records if r.kind == "vsan_health_test"}
    assert tests["com.vmware.vsan.health.test.objecthealth"] == "yellow"
    assert res.metrics[0].metric == "capacity_used_pct"

    FakeSession.vsan = RuntimeError("vsanHealth endpoint unavailable")
    with pytest.raises(UpstreamError):
        await conn.collect("vsan", None, True)


async def test_unknown_category(conn):
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("nope", None, True)


def test_helpers():
    assert vm.clean_id(" Default string ") is None and vm.clean_id("ABC123") == "ABC123"
    assert vm.g(NS(a=NS(b=None)), "a.b.c", "d") == "d"
    assert vm.pct(1, 0) is None and vm.pct(None, 5) is None and vm.pct(1, 4) == 25.0
    assert vm.iso(datetime(2026, 1, 1, 12, 0)) == "2026-01-01T12:00:00Z" and vm.iso("x") is None
    assert vm._cert_not_after(b"not a cert") is None


def test_pyvmomi_types_resolve():
    """The property type names used with the PropertyCollector exist in the pinned pyVmomi."""
    from pyVmomi import vim

    for t in ("HostSystem", "VirtualMachine", "Datastore", "ClusterComputeResource", "DistributedVirtualSwitch"):
        assert vm._resolve_type(vim, t)
    assert hasattr(vim.cluster, "VsanVcClusterHealthSystem") and hasattr(vim.cluster, "VsanSpaceReportSystem")


def test_default_checks_reference_real_categories_kinds_and_attributes(monkeypatch):
    # attribute names actually produced by the normalisers
    produced = {
        "esxi_host": set(vm.normalise_host(mo("host-1"), host_props())[0].attributes),
        "vm": set(vm.normalise_vm(mo("vm-1"), vm_props())[0].attributes),
        "datastore": set(vm.normalise_datastore(mo("ds-1"), {"summary": NS()})[0].attributes),
        "cluster": set(vm.normalise_cluster(mo("domain-c1"), {})[0].attributes),
        "distributed_vswitch": set(vm.normalise_dvs(mo("dvs-1"), {}).attributes),
        "alarm": {"severity", "status"},
        "vsan_cluster": {"overall_health", "capacity_used_pct"},
        "vsan_health_test": {"health"},
    }
    net = {r.kind: set(r.attributes) for r in vm.normalise_host_network(mo("host-1"), host_props())}
    produced.update(net)
    cats = {c.key: c for c in VMwareVCenterConnector.categories}
    cap_keys = {c.key for c in VMwareVCenterConnector.capability_matrix}
    keys = [c["key"] for c in VMwareVCenterConnector.default_checks]
    assert len(keys) == len(set(keys))
    for chk in VMwareVCenterConnector.default_checks:
        assert chk["key"].startswith("vmware.")
        assert chk["record_kind"] in cats[chk["category"]].kinds, chk["key"]
        for f in [chk["spec"]["field"]] + [a["field"] for a in chk["applicability"]]:
            assert f in produced[chk["record_kind"]], (chk["key"], f)
        assert chk["capability_key"] is None or chk["capability_key"] in cap_keys
        json.dumps(chk)
    # a powered-off VM must never fault by default
    assert not any(c["spec"]["field"] == "power_state" and c["record_kind"] == "vm"
                   for c in VMwareVCenterConnector.default_checks)
