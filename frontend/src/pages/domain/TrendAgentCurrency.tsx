/** Is the Trend agent current, are its protection components current, and has the device been online to update? */
import { Link } from "react-router-dom";
import { DataTable, type Column, type FilterDef } from "@/components/table/DataTable";
import { Badge, RelativeTime } from "@/components/ui/misc";
import { Tooltip } from "@/components/ui/tooltip";

interface Row {
  agent_allowance_days: number; components_allowance_hours: number;
  id: number; name: string; asset_id: string | null; asset_name: string | null; endpoint_class: string | null;
  agent_version: string | null; agent_version_status: string | null; agent_out_of_date_since: string | null; agent_verdict: Verdict;
  agent_latest_entered: string | null; agent_latest_source: "entered" | "derived" | "offered" | null; agent_behind_entered: boolean | null; agent_versions_allowed_behind: number; component_versions_known: boolean;
  tracked_components: { name: string; version: string | null; latest: string; updated_at: string | null; behind: boolean | null; releases_behind: number | null; source: "entered" | "derived" }[];
  component_versions_allowed_behind: number;
  components_behind_entered: number | null;
  agent_release: string | null; agent_release_latest: string | null; agent_releases_behind: number | null;
  component_version: string | null; components_updated_at: string | null; components_out_of_date_since: string | null; components_verdict: Verdict;
  trend_last_connected_at: string | null; ninjaone_last_contact_at: string | null; last_live_at: string | null;
}
type Verdict = "current" | "recent" | "offline" | "overdue" | "unknown";

const AGENT_STATUS: Record<string, string> = {
  latestVersion: "Latest version", controlledLatestVersion: "Latest allowed by policy", updateRecommended: "Update recommended", updateFailed: "Update failed",
  agentEndOfLife: "End of life", osVersionNotSupported: "OS version not supported", unknownVersions: "Not reported by Trend",
};
const VERDICT: Record<Verdict, { label: string; cls: string; tip: (allowance: string) => string }> = {
  current: { label: "Up to date", cls: "bg-ok-soft text-ok", tip: () => "Trend reports this as up to date." },
  recent: { label: "Out of date – within allowance", cls: "bg-muted text-fg-muted", tip: (a) => `First seen out of date less than ${a} ago, and not far enough behind the latest release to count regardless. Not raised as an issue yet.` },
  offline: { label: "Out of date – device offline", cls: "bg-unknown-soft text-unknown", tip: (a) => `Out of date, but the device has not been online in Trend or NinjaOne in the last ${a}, so it could not have updated. Not raised as an issue.` },
  overdue: { label: "Out of date", cls: "bg-warn-soft text-warn", tip: (a) => `Out of date for more than ${a} although the device has been online in that time. Raised as an issue.` },
  unknown: { label: "Not reported", cls: "border border-border text-fg-muted", tip: () => "Trend did not report a definite status. It is not assumed to be up to date." },
};

function VerdictBadge({ v, allowance }: { v: Verdict; allowance: string }) {
  const d = VERDICT[v] ?? VERDICT.unknown;
  return <Tooltip content={d.tip(allowance)}><span><Badge className={d.cls}>{d.label}</Badge></span></Tooltip>;
}

function ComponentVersions({ r }: { r: Row }) {
  if (!r.component_versions_known) return <Tooltip content="Component versions are read every few hours, and only for devices that connected to Trend in the last 14 days."><span className="text-xs text-fg-subtle">not read</span></Tooltip>;
  if (!r.tracked_components.length) return <Tooltip content="No latest version is known yet for this device’s components: no device Trend reports as up to date has had its versions read, and none has been entered in System Settings."><span className="text-fg-subtle">—</span></Tooltip>;
  const list = (
    <div className="space-y-0.5 text-left">
      {r.tracked_components.map((c) => <div key={c.name} className="tabular">{c.name}: {c.version ?? "not reported"} {c.releases_behind === 0 ? "(latest)" : c.releases_behind === null ? `(latest ${c.latest})` : `→ latest ${c.latest}, ${c.releases_behind} behind${c.behind ? "" : " - within allowance"}`}{c.source === "entered" ? " ·entered" : ""}</div>)}
      <div className="pt-1 text-fg-subtle">Allowed: up to {r.component_versions_allowed_behind} release{r.component_versions_allowed_behind === 1 ? "" : "s"} behind the latest (N-{r.component_versions_allowed_behind}).</div>
    </div>);
  if (r.tracked_components.length === 1) {
    const c = r.tracked_components[0];
    return <Tooltip content={list}><span className="tabular text-xs"><span className={c.behind ? "font-medium text-warn" : undefined}>{c.version ?? "not reported"}</span><span className="text-fg-subtle"> / latest {c.latest}</span></span></Tooltip>;
  }
  const n = r.components_behind_entered ?? 0;
  return <Tooltip content={list}><span className={n ? "text-xs font-medium text-warn" : "text-xs text-fg-muted"}>{n ? `${n} of ${r.tracked_components.length} beyond N-${r.component_versions_allowed_behind}` : `All ${r.tracked_components.length} within N-${r.component_versions_allowed_behind}`}</span></Tooltip>;
}

const days = (n: number) => `${n} day${n === 1 ? "" : "s"}`;
const hours = (n: number) => (n % 24 === 0 && n >= 48 ? `${n} hours (${n / 24} days)` : `${n} hour${n === 1 ? "" : "s"}`);

export function TrendAgentCurrency({ instanceId, endpointClass }: { instanceId: string; endpointClass: "server" | "workstation" }) {
  const what = endpointClass === "server" ? "servers" : "workstations";
  const columns: Column<Row>[] = [
    { id: "asset", header: "Asset", sortKey: "name", pinned: true, minWidth: 180, cell: (r) => r.asset_id
      ? <Link to={`/assets/${r.asset_id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-accent hover:underline" title="Open the unified asset">{r.asset_name || r.name}</Link>
      : <Link to={`/records/${r.id}`} onClick={(e) => e.stopPropagation()} className="font-medium hover:underline" title="Not matched to an asset yet - opens the Trend record">{r.name}</Link> },
    { id: "agent", header: "Agent", sortKey: "agent_verdict", width: 220, cell: (r) => <VerdictBadge v={r.agent_verdict} allowance={days(r.agent_allowance_days)} /> },
    { id: "agent_status", header: "Agent status (Trend)", sortKey: "agent_version_status", width: 170, cell: (r) => <span className="text-xs">{r.agent_version_status ? AGENT_STATUS[r.agent_version_status] ?? r.agent_version_status : "—"}</span> },
    { id: "agent_version", header: "Agent version", sortKey: "agent_version", width: 190, cell: (r) => (
      <span className="tabular text-xs">
        <span className={r.agent_behind_entered ? "font-medium text-warn" : undefined}>{r.agent_version ?? "—"}</span>
        {r.agent_latest_entered && <Tooltip content={`Latest ${r.agent_latest_source === "entered" ? "as entered in System Settings" : r.agent_latest_source === "offered" ? "release Trend currently offers" : "as run by devices Trend reports as up to date"}. ${r.agent_releases_behind === null ? (r.agent_behind_entered ? "This device is older." : "") : r.agent_releases_behind === 0 ? "This device is on it." : `This device is ${r.agent_releases_behind} release${r.agent_releases_behind === 1 ? "" : "s"} behind - ${r.agent_behind_entered ? "beyond" : "within"} the allowance of N-${r.agent_versions_allowed_behind}.`}`}>
          <span className="text-fg-subtle"> / latest {r.agent_latest_entered}</span></Tooltip>}
      </span>) },
    { id: "component_versions", header: "Component versions", sortKey: "components_behind_entered", width: 250, cell: (r) => <ComponentVersions r={r} /> },
    { id: "agent_release", header: "Agent release", sortKey: "agent_release", width: 110, cell: (r) => <span className="tabular text-xs">{r.agent_release ?? "—"}</span> },
    { id: "agent_latest", header: "Latest available", sortKey: "agent_release_latest", width: 120, cell: (r) => <span className="tabular text-xs">{r.agent_release_latest ?? "—"}</span> },
    { id: "agent_behind", header: "Releases behind", sortKey: "agent_releases_behind", width: 120, align: "right", cell: (r) => r.agent_releases_behind === null || r.agent_releases_behind === undefined
      ? <Tooltip content="Trend did not report which release this endpoint is on, or it is not one of the releases currently offered."><span className="text-fg-subtle">—</span></Tooltip>
      : <span className={r.agent_behind_entered ? "tabular font-medium text-warn" : "tabular text-fg-muted"}>{r.agent_releases_behind}</span> },
    { id: "agent_since", header: "Agent out of date since", sortKey: "agent_out_of_date_since", width: 160, cell: (r) => r.agent_out_of_date_since ? <RelativeTime value={r.agent_out_of_date_since} /> : <span className="text-fg-subtle">—</span> },
    { id: "components", header: "Components", sortKey: "components_verdict", width: 220, cell: (r) => <VerdictBadge v={r.components_verdict} allowance={hours(r.components_allowance_hours)} /> },
    { id: "components_updated", header: "Components last updated", sortKey: "components_updated_at", width: 170, cell: (r) => r.components_updated_at ? <RelativeTime value={r.components_updated_at} />
      : r.components_out_of_date_since ? <Tooltip content="Trend did not give an update time; this is when OpsIQ first saw the components out of date."><span className="text-fg-muted">seen outdated <RelativeTime value={r.components_out_of_date_since} /></span></Tooltip>
      : <span className="text-fg-subtle">—</span> },
    { id: "live", header: "Last online", sortKey: "last_live_at", width: 130, cell: (r) => <RelativeTime value={r.last_live_at} /> },
    { id: "trend_seen", header: "Last seen in Trend", sortKey: "trend_last_connected_at", width: 140, defaultHidden: true, cell: (r) => <RelativeTime value={r.trend_last_connected_at} /> },
    { id: "ninja_seen", header: "Last NinjaOne check-in", sortKey: "ninjaone_last_contact_at", width: 160, defaultHidden: true, cell: (r) => r.ninjaone_last_contact_at ? <RelativeTime value={r.ninjaone_last_contact_at} /> : <span className="text-fg-subtle">Not in NinjaOne</span> },
    { id: "class", header: "Class", sortKey: "endpoint_class", width: 110, defaultHidden: true, cell: (r) => <span className="text-xs">{r.endpoint_class ?? "—"}</span> },
  ];
  const filters: FilterDef[] = [
    { key: "hide_recent", label: "Hide within allowance", type: "checkbox", placeholder: `Leave out ${what} that have been out of date for less than their allowance (set under System Settings).` },
    { key: "hide_offline", label: "Hide devices not online", type: "checkbox", placeholder: "Leave out devices that have not been online in Trend or NinjaOne within that same period - they could not have updated." },
    { key: "state", label: "Show", type: "select", options: [{ value: "out_of_date", label: "Out of date only" }, { value: "all", label: "Every endpoint" }] },
  ];
  return (
    <>
      <DataTable<Row> tableId={`trend-agent-currency-${endpointClass}`} endpoint="/security/trend-agents" columns={columns} rowKey={(r) => r.id}
        baseParams={{ instance_id: instanceId || undefined, endpoint_class: endpointClass }} filters={filters} defaultFilters={{ hide_recent: "true", hide_offline: "true", state: "out_of_date" }}
        defaultSort="name" searchable="Search endpoint name" exportName={`opsiq-trend-agents-${what}`}
        emptyTitle="Nothing is out of date" emptyBody="No endpoint matches the current view. Untick the boxes above to include devices that are within their allowance or have not been online." />
      <p className="mt-2 text-2xs text-fg-subtle">
        With both boxes ticked this list is exactly what raises issues for {what}: an agent out of date, or components not updated, for longer than the allowance, on a device that has been online (in Trend or NinjaOne) in that time.
        Allowances are set separately for servers and workstations under <Link className="underline" to="/admin/settings">System Settings</Link>; hover a status to see the one applied.
        “Agent out of date since” is when OpsIQ first saw it out of date - Trend does not provide that date.
        Trend publishes no “latest” version, so it is worked out: the version run by the devices Trend itself reports as up to date. A version entered under System Settings overrides it. The comparison is shown for information and does not change what raises an issue.
        “Latest available” is the newest agent release Trend currently offers (releases are named by month, e.g. 202408) and “Releases behind” counts how far the device is from it. That is information only:
        a device your version control policy deliberately holds back is still compliant, and it is Trend’s own agent status that decides whether an issue is raised.
      </p>
    </>
  );
}
