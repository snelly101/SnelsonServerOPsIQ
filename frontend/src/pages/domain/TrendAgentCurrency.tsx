/** Is the Trend agent current, are its protection components current, and has the device been online to update? */
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { DataTable, type Column, type FilterDef } from "@/components/table/DataTable";
import type { EmptyVariant } from "@/components/ui/empty-state";
import { Badge, RelativeTime } from "@/components/ui/misc";
import { Tooltip } from "@/components/ui/tooltip";
import { api } from "@/lib/api";
import { collectionEmptyState, type AssuranceItem } from "./shared";

interface Row {
  agent_allowance_days: number; components_allowance_hours: number; agent_online_days: number; component_online_days: number;
  id: number; name: string; asset_id: string | null; asset_name: string | null; endpoint_class: string | null;
  agent_version: string | null; agent_version_status: string | null; agent_out_of_date_since: string | null; agent_verdict: Verdict;
  agent_latest_entered: string | null; agent_latest_source: "entered" | "derived" | "offered" | null; agent_behind_entered: boolean | null; agent_versions_allowed_behind: number; component_versions_known: boolean;
  tracked_components: { name: string; version: string | null; latest: string; updated_at: string | null; behind: boolean | null; releases_behind: number | null; source: "entered" | "derived" }[];
  component_versions_allowed_behind: number;
  components_behind_entered: number | null; components_unknown: number | null; components_differ: number | null;
  agent_beyond_versions: boolean; agent_by_entered_version: boolean; components_beyond_versions: boolean; components_by_entered_version: boolean;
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
  offline: { label: "Out of date – device offline", cls: "bg-unknown-soft text-unknown", tip: () => "Out of date, but the device has not been online in Trend or NinjaOne recently enough to have updated (the period is set under System Settings). Not raised as an issue." },
  overdue: { label: "Out of date", cls: "bg-warn-soft text-warn", tip: (a) => `Out of date for more than ${a} although the device has been online in that time. Raised as an issue.` },
  unknown: { label: "Not reported", cls: "border border-border text-fg-muted", tip: () => "Trend did not report a definite status. It is not assumed to be up to date." },
};

/** ``beyond``: further behind the latest version than allowed, so the time allowance does not apply. ``byEntered``: Trend gave no status. */
function VerdictBadge({ v, allowance, beyond, byEntered }: { v: Verdict; allowance: string; beyond?: boolean; byEntered?: boolean }) {
  const d = VERDICT[v] ?? VERDICT.unknown;
  const tip = (v === "overdue" || v === "offline") && beyond
    ? `${byEntered ? "Trend did not report a status, but the installed version is" : "Out of date, and"} further behind the latest version${byEntered ? " entered in System Settings" : ""} than allowed, so the time allowance does not apply. ${v === "overdue" ? "Raised as an issue." : "The device has not been online recently enough to have updated, so it is not raised as an issue."}`
    : d.tip(allowance);
  return <Tooltip content={tip}><span><Badge className={d.cls}>{d.label}</Badge></span></Tooltip>;
}

/**
 * The text shown for a device's compared components. A component whose version the device did not
 * report is counted as "not reported" - never as within the allowance.
 */
export function componentSummary(total: number, beyond: number | null, unknown: number | null, allowed: number): { text: string; tone: "warn" | "unknown" | "muted" } {
  const n = beyond ?? 0, u = unknown ?? 0;
  const notReported = u ? ` · ${u} not reported` : "";
  if (n) return { text: `${n} of ${total} beyond N-${allowed}${notReported}`, tone: "warn" };
  if (u) return { text: u === total ? `${total} not reported` : `${total - u} of ${total} within N-${allowed}${notReported}`, tone: "unknown" };
  return { text: `All ${total} within N-${allowed}`, tone: "muted" };
}

/**
 * What an empty list on these tabs means. "Nothing is out of date" is only said when the endpoints
 * were collected, completely and recently; otherwise the reason there is nothing to show is given.
 */
export function currencyEmptyState(rel: AssuranceItem[] | undefined, loading = false): { variant: EmptyVariant; title?: string; body?: ReactNode } {
  if (rel === undefined) {
    return loading ? { variant: "no-records", title: "Nothing listed", body: "Checking the state of the Trend collection…" }
      : { variant: "no-records", title: "Nothing listed", body: "The state of the Trend collection could not be read, so this is not confirmation that every device is up to date." };
  }
  const e = collectionEmptyState(rel, true);
  if (!e.collected) return e;
  const doubt = rel.find((a) => a.status === "stale") ? "is out of date (stale)" : rel.find((a) => a.status === "partial") ? "was incomplete" : null;
  if (doubt) {
    return { variant: "no-records", title: "Nothing listed – but the collection cannot be relied on",
      body: `The latest collection of Trend endpoints ${doubt}, so an empty list is not confirmation that every device is up to date. See the data assurance status above.` };
  }
  return { variant: "no-records", title: "Nothing is out of date",
    body: "No endpoint matches the current view. Untick the boxes above to include devices that are within their allowance or have not been online." };
}

function ComponentVersions({ r }: { r: Row }) {
  if (!r.component_versions_known) return <Tooltip content="Component versions are read every few hours, and only for devices that connected to Trend in the last 14 days."><span className="text-xs text-fg-subtle">not read</span></Tooltip>;
  if (!r.tracked_components.length) return <Tooltip content="No latest version is known yet for this device’s components: no device Trend reports as up to date has had its versions read, and none has been entered in System Settings."><span className="text-fg-subtle">—</span></Tooltip>;
  const list = (
    <div className="space-y-0.5 text-left">
      {r.tracked_components.map((c) => <div key={c.name} className="tabular">{c.name}: {c.version ?? "not reported"} {c.releases_behind === 0 ? "(latest)" : c.releases_behind === null ? `(latest ${c.latest})` : `→ latest ${c.latest}, ${c.releases_behind} behind${c.behind || r.components_differ ? "" : " - within allowance"}`}{c.source === "entered" ? " ·entered" : ""}</div>)}
      <div className="pt-1 text-fg-subtle">Allowed: up to {r.component_versions_allowed_behind} release{r.component_versions_allowed_behind === 1 ? "" : "s"} behind the latest (N-{r.component_versions_allowed_behind}).</div>
    </div>);
  if (r.tracked_components.length === 1) {
    const c = r.tracked_components[0];
    return <Tooltip content={list}><span className="tabular text-xs"><span className={c.behind ? "font-medium text-warn" : undefined}>{c.version ?? "not reported"}</span><span className="text-fg-subtle"> / latest {c.latest}</span></span></Tooltip>;
  }
  if (r.components_differ) {
    return <Tooltip content={<div className="space-y-1 text-left"><div>Trend reports these components as up to date, so this is not counted as out of date. {r.components_differ} of {r.tracked_components.length} differ from the newest version seen on other devices:</div>{list}</div>}>
      <span className="text-xs text-fg-muted">Up to date per Trend · {r.components_differ} differ</span></Tooltip>;
  }
  const s = componentSummary(r.tracked_components.length, r.components_behind_entered, r.components_unknown, r.component_versions_allowed_behind);
  return <Tooltip content={list}><span className={s.tone === "warn" ? "text-xs font-medium text-warn" : s.tone === "unknown" ? "text-xs text-unknown" : "text-xs text-fg-muted"}>{s.text}</span></Tooltip>;
}

const days = (n: number) => `${n} day${n === 1 ? "" : "s"}`;
const hours = (n: number) => (n % 24 === 0 && n >= 48 ? `${n} hours (${n / 24} days)` : `${n} hour${n === 1 ? "" : "s"}`);

export function TrendAgentCurrency({ instanceId, endpointClass, view }: { instanceId: string; endpointClass: "server" | "workstation"; view: "agent" | "components" }) {
  const what = endpointClass === "server" ? "servers" : "workstations";
  // An empty list must not read as "all up to date" when the endpoints were never (or not properly) collected.
  const assurance = useQuery<{ items: AssuranceItem[] }>({ queryKey: ["/assurance"], queryFn: () => api.get("/assurance"), staleTime: 30_000 });
  const empty = currencyEmptyState(assurance.data?.items.filter((a) => a.type_key === "trend_vision_one" && a.category === "endpoints" && (!instanceId || a.instance_id === instanceId)), assurance.isLoading);
  // Read left to right: which device, has it been online, then the agent, then the components.
  const all: Column<Row>[] = [
    { id: "asset", header: "Asset", sortKey: "name", pinned: true, minWidth: 170, cell: (r) => r.asset_id
      ? <Link to={`/assets/${r.asset_id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-accent hover:underline" title="Open the unified asset">{r.asset_name || r.name}</Link>
      : <Link to={`/records/${r.id}`} onClick={(e) => e.stopPropagation()} className="font-medium hover:underline" title="Not matched to an asset yet - opens the Trend record">{r.name}</Link> },
    { id: "live", header: "Last online", sortKey: "last_live_at", width: 120, cell: (r) => <RelativeTime value={r.last_live_at} /> },

    { id: "agent", header: "Agent", sortKey: "agent_verdict", width: 210, cell: (r) => <VerdictBadge v={r.agent_verdict} allowance={days(r.agent_allowance_days)} beyond={r.agent_beyond_versions} byEntered={r.agent_by_entered_version} /> },
    { id: "agent_version", header: "Agent version", sortKey: "agent_version", width: 110, cell: (r) => <span className={r.agent_behind_entered ? "tabular text-xs font-medium text-warn" : "tabular text-xs"}>{r.agent_version ?? "—"}</span> },
    { id: "agent_latest", header: "Latest agent", sortKey: "agent_latest_entered", width: 110, cell: (r) => r.agent_latest_entered
      ? <Tooltip content={`Latest ${r.agent_latest_source === "entered" ? "as entered in System Settings" : r.agent_latest_source === "offered" ? "release Trend currently offers" : "as run by devices Trend reports as up to date"}.`}><span className="tabular text-xs text-fg-muted">{r.agent_latest_entered}</span></Tooltip>
      : <span className="text-fg-subtle">—</span> },
    { id: "agent_behind", header: "Releases behind", sortKey: "agent_releases_behind", width: 125, align: "right", cell: (r) => r.agent_releases_behind === null || r.agent_releases_behind === undefined
      ? <Tooltip content="The agent version is not in Trend’s monthly release form, so the gap cannot be counted."><span className="text-fg-subtle">—</span></Tooltip>
      : <Tooltip content={r.agent_releases_behind === 0 ? "On the latest release." : `${r.agent_releases_behind} release${r.agent_releases_behind === 1 ? "" : "s"} behind - ${r.agent_behind_entered ? "beyond" : "within"} the allowance of N-${r.agent_versions_allowed_behind}.`}>
          <span className={r.agent_behind_entered ? "tabular font-medium text-warn" : "tabular text-fg-muted"}>{r.agent_releases_behind}</span></Tooltip> },

    { id: "components", header: "Components", sortKey: "components_verdict", width: 210, cell: (r) => <VerdictBadge v={r.components_verdict} allowance={hours(r.components_allowance_hours)} beyond={r.components_beyond_versions} byEntered={r.components_by_entered_version} /> },
    { id: "components_since", header: "First seen out of date", sortKey: "components_out_of_date_since", width: 160, cell: (r) => r.components_out_of_date_since && r.components_verdict !== "current"
      ? <Tooltip content="When OpsIQ first saw Trend report these components as outdated. The allowance is counted from here."><span><RelativeTime value={r.components_out_of_date_since} /></span></Tooltip>
      : <span className="text-fg-subtle">—</span> },
    { id: "components_updated", header: "Last component update", sortKey: "components_updated_at", width: 160, cell: (r) => r.components_updated_at
      ? <Tooltip content="The most recent update of any one component, as Trend’s console shows it. For information: one component updating says nothing about the others, so the allowance is not counted from this."><span><RelativeTime value={r.components_updated_at} /></span></Tooltip>
      : <span className="text-fg-subtle">—</span> },
    { id: "component_versions", header: "Component versions", sortKey: "components_behind_entered", width: 190, cell: (r) => <ComponentVersions r={r} /> },

    // detail, off by default (Columns button)
    { id: "agent_status", header: "Agent status (Trend)", sortKey: "agent_version_status", width: 170, defaultHidden: true, cell: (r) => <span className="text-xs">{r.agent_version_status ? AGENT_STATUS[r.agent_version_status] ?? r.agent_version_status : "—"}</span> },
    { id: "agent_since", header: "Agent first seen out of date", sortKey: "agent_out_of_date_since", width: 180, defaultHidden: true, cell: (r) => r.agent_out_of_date_since ? <RelativeTime value={r.agent_out_of_date_since} /> : <span className="text-fg-subtle">—</span> },
    { id: "agent_release", header: "Agent update policy", sortKey: "agent_release", width: 140, defaultHidden: true, cell: (r) => <span className="tabular text-xs">{r.agent_release ?? "—"}</span> },
    { id: "trend_seen", header: "Last seen in Trend", sortKey: "trend_last_connected_at", width: 140, defaultHidden: true, cell: (r) => <RelativeTime value={r.trend_last_connected_at} /> },
    { id: "ninja_seen", header: "Last NinjaOne check-in", sortKey: "ninjaone_last_contact_at", width: 160, defaultHidden: true, cell: (r) => r.ninjaone_last_contact_at ? <RelativeTime value={r.ninjaone_last_contact_at} /> : <span className="text-fg-subtle">Not in NinjaOne</span> },
    { id: "class", header: "Class", sortKey: "endpoint_class", width: 110, defaultHidden: true, cell: (r) => <span className="text-xs">{r.endpoint_class ?? "—"}</span> },
  ];
  const AGENT_COLS = ["agent", "agent_version", "agent_latest", "agent_behind", "agent_status", "agent_since", "agent_release"];
  const COMPONENT_COLS = ["components", "components_since", "components_updated", "component_versions"];
  const drop = new Set(view === "agent" ? COMPONENT_COLS : AGENT_COLS);
  const columns = all.filter((c) => !drop.has(c.id));
  const filters: FilterDef[] = [
    ...(view === "agent" ? [{ key: "agent_eol", label: "Agent end of life", type: "checkbox" as const, placeholder: `Only ${what} whose agent Trend reports as end of life.` }] : []),
    { key: "hide_recent", label: "Hide within allowance", type: "checkbox", placeholder: `Leave out ${what} that have been out of date for less than their allowance (set under System Settings).` },
    { key: "hide_offline", label: "Hide devices not online", type: "checkbox", placeholder: "Leave out devices that have not been online in Trend or NinjaOne recently enough to have updated. How recently is set under System Settings (“Counts as online if seen within”)." },
    { key: "state", label: "Show", type: "select", options: [{ value: "out_of_date", label: "Out of date only" }, { value: "all", label: "Every endpoint" }] },
  ];
  return (
    <>
      <DataTable<Row> tableId={`trend-${view}-currency-${endpointClass}`} endpoint="/security/trend-agents" columns={columns} rowKey={(r) => r.id}
        baseParams={{ instance_id: instanceId || undefined, endpoint_class: endpointClass, focus: view }} filters={filters} defaultFilters={{ hide_recent: "true", hide_offline: "true", state: "out_of_date" }}
        defaultSort="name" searchable="Search endpoint name" exportName={`opsiq-trend-${view}-${what}`}
        emptyVariant={empty.variant} emptyTitle={empty.title} emptyBody={empty.body} />
      <p className="mt-2 text-2xs text-fg-subtle">
        With both “Hide” boxes ticked, this list is what raises {view === "agent" ? "agent" : "component"} issues for {what}: the list and the check use the same rules. Trend’s own status decides; a version comparison only counts against a latest version entered under <Link className="underline" to="/admin/settings">System Settings</Link>, where the allowances are set too. Hover any status or number for how it was worked out. More columns are available under Columns.
      </p>
    </>
  );
}
