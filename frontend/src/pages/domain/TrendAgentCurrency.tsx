/**
 * Is the Trend agent current, is the spyware / grayware pattern current, and has the device been online to update?
 * Component currency is decided on the monitored components alone (spyware / grayware unless the Trend integration
 * names others); Trend’s own overall component status is shown for information and decides nothing.
 */
import { useQuery } from "@tanstack/react-query";
import { CalendarClock } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DataTable, type Column, type FilterDef } from "@/components/table/DataTable";
import { parseTableState } from "@/components/table/state";
import { Button } from "@/components/ui/button";
import type { EmptyVariant } from "@/components/ui/empty-state";
import { Badge, RelativeTime } from "@/components/ui/misc";
import { Tooltip } from "@/components/ui/tooltip";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { CollectionNote } from "./CollectionNote";
import { ExemptDialog, exemptionColumns, type ExemptFields } from "./exemptions";
import { collectionEmptyState, type AssuranceItem } from "./shared";

interface Row extends ExemptFields {
  agent_allowance_days: number; components_allowance_hours: number; agent_online_days: number; component_online_days: number;
  id: number; name: string; asset_id: string | null; asset_name: string | null; endpoint_class: string | null;
  agent_version: string | null; agent_version_status: string | null; agent_out_of_date_since: string | null; agent_verdict: Verdict;
  agent_latest_entered: string | null; agent_latest_source: "entered" | "derived" | "offered" | null; agent_behind_entered: boolean | null; agent_versions_allowed_behind: number; component_versions_known: boolean;
  tracked_components: { name: string; version: string | null; latest: string | null; updated_at: string | null; behind: boolean | null; releases_behind: number | null; source: "entered" | "seen" | null }[];
  component_versions_allowed_behind: number;
  components_behind: number | null; components_unknown: number | null; components_detail: string;
  components_read_at: string | null; components_behind_since: string | null;
  agent_beyond_versions: boolean; agent_by_entered_version: boolean;
  agent_release: string | null; agent_release_latest: string | null; agent_releases_behind: number | null;
  component_version: string | null; components_updated_at: string | null; components_verdict: ComponentVerdict;
  trend_last_connected_at: string | null; ninjaone_last_contact_at: string | null; last_live_at: string | null;
}
type Verdict = "current" | "recent" | "offline" | "overdue" | "unknown";
type ComponentVerdict = Verdict | "none";

const AGENT_STATUS: Record<string, string> = {
  latestVersion: "Latest version", controlledLatestVersion: "Latest allowed by policy", updateRecommended: "Update recommended", updateFailed: "Update failed",
  agentEndOfLife: "End of life", osVersionNotSupported: "OS version not supported", unknownVersions: "Not reported by Trend",
};
const COMPONENT_STATUS: Record<string, string> = {
  latestVersion: "Latest version", controlledLatestVersion: "Latest allowed by policy", outdatedVersion: "Outdated", unknownVersions: "Not reported by Trend",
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
    ? `${byEntered ? "Trend did not report a status, but the installed version is" : "Out of date, and"} further behind the latest version${byEntered ? " entered in System Settings" : ""} than allowed, so the time allowance does not apply.${v === "offline" ? " The device has not been online recently enough to have updated, so it is not raised as an issue." : " Raised as an issue."}`
    : d.tip(allowance);
  return <Tooltip content={tip}><span><Badge className={d.cls}>{d.label}</Badge></span></Tooltip>;
}

/** The spyware / grayware verdict in words. ``detail`` is the reason the server gave (which version, or why it is not known). */
export function componentVerdictText(v: ComponentVerdict, allowance: string, allowed: number, detail = ""): { label: string; cls: string; tip: string } {
  const behind = `more than ${allowed} version${allowed === 1 ? "" : "s"} behind the latest`;
  const why = detail ? ` ${detail.charAt(0).toUpperCase()}${detail.slice(1)}.` : "";
  switch (v) {
    case "current": return { label: "Up to date", cls: "bg-ok-soft text-ok", tip: `On the latest version, or within ${allowed} version${allowed === 1 ? "" : "s"} of it.` };
    case "recent": return { label: "Behind – within allowance", cls: "bg-muted text-fg-muted", tip: `First read as behind less than ${allowance} ago. Not raised as an issue yet.${why}` };
    case "offline": return { label: "Behind – device offline", cls: "bg-unknown-soft text-unknown", tip: `The device has not been online in Trend or NinjaOne recently enough to have updated, so it is not raised as an issue.${why}` };
    case "overdue": return { label: "Out of date", cls: "bg-warn-soft text-warn", tip: `${behind.charAt(0).toUpperCase()}${behind.slice(1)} for more than ${allowance}, although the device has been online. Raised as an issue.${why}` };
    case "none": return { label: "Not applicable", cls: "border border-border text-fg-muted", tip: "This device reports no spyware / grayware component, so there is nothing to compare." };
    default: return { label: "Not known", cls: "bg-unknown-soft text-unknown", tip: `It is not assumed to be up to date.${why}` };
  }
}

function ComponentVerdictBadge({ r, allowance }: { r: Row; allowance: string }) {
  const d = componentVerdictText(r.components_verdict, allowance, r.component_versions_allowed_behind, r.components_detail);
  return <Tooltip content={d.tip}><span><Badge className={d.cls}>{d.label}</Badge></span></Tooltip>;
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
export function currencyEmptyState(rel: AssuranceItem[] | undefined, loading = false, view: "agent" | "components" = "agent"): { variant: EmptyVariant; title?: string; body?: ReactNode } {
  if (rel === undefined) {
    return loading ? { variant: "no-records", title: "Nothing listed", body: "Checking the state of the Trend collection…" }
      : { variant: "no-records", title: "Nothing listed", body: "The state of the Trend collection could not be read, so this is not confirmation that every device is up to date." };
  }
  const e = collectionEmptyState(rel, true);
  if (!e.collected) return e;
  const doubt = rel.find((a) => a.status === "stale") ? "is out of date (stale)" : rel.find((a) => a.status === "partial") ? "was incomplete" : null;
  if (doubt) {
    return { variant: "no-records", title: "Nothing listed – but the collection cannot be relied on",
      body: `The latest collection of Trend ${view === "components" ? "endpoints or their component versions" : "endpoints"} ${doubt}, so an empty list is not confirmation that every device is up to date. See the data assurance status above.` };
  }
  return { variant: "no-records", title: "Nothing is out of date",
    body: view === "components"
      ? "No endpoint matches the current view. Untick the boxes above to include devices that are within their allowance or have not been online, or choose Show → Not known for devices whose version could not be read."
      : "No endpoint matches the current view. Untick the boxes above to include devices that are within their allowance or have not been online." };
}

function ComponentVersions({ r }: { r: Row }) {
  if (!r.component_versions_known) return <Tooltip content="Versions are read from each device every few hours, and only for devices that connected to Trend in the last 14 days. This device’s have not been read."><span className="text-xs text-unknown">not read</span></Tooltip>;
  if (!r.tracked_components.length) return <Tooltip content="This device was read and reports no spyware / grayware component."><span className="text-xs text-fg-subtle">none on this device</span></Tooltip>;
  const list = (
    <div className="space-y-0.5 text-left">
      {r.tracked_components.map((c) => <div key={c.name} className="tabular">{c.name}: {c.version ?? "not reported"} {c.releases_behind === 0 ? "(latest)" : c.releases_behind === null ? `(latest ${c.latest ?? "not known"})` : `→ latest ${c.latest}, ${c.releases_behind} behind`}{c.source === "entered" ? " · latest as entered in System Settings" : ""}</div>)}
      <div className="pt-1 text-fg-subtle">Allowed: up to {r.component_versions_allowed_behind} version{r.component_versions_allowed_behind === 1 ? "" : "s"} behind the latest (N-{r.component_versions_allowed_behind}). The latest is the newest version seen on any device unless one is entered in System Settings.</div>
    </div>);
  if (r.tracked_components.length === 1) {
    const c = r.tracked_components[0];
    return <Tooltip content={list}><span className="tabular text-xs"><span className={c.behind ? "font-medium text-warn" : c.version ? undefined : "text-unknown"}>{c.version ?? "not reported"}</span><span className="text-fg-subtle"> / latest {c.latest ?? "not known"}</span></span></Tooltip>;
  }
  const s = componentSummary(r.tracked_components.length, r.components_behind, r.components_unknown, r.component_versions_allowed_behind);
  return <Tooltip content={list}><span className={s.tone === "warn" ? "text-xs font-medium text-warn" : s.tone === "unknown" ? "text-xs text-unknown" : "text-xs text-fg-muted"}>{s.text}</span></Tooltip>;
}

const days = (n: number) => `${n} day${n === 1 ? "" : "s"}`;
const hours = (n: number) => (n % 24 === 0 && n >= 48 ? `${n} hours (${n / 24} days)` : `${n} hour${n === 1 ? "" : "s"}`);

export function TrendAgentCurrency({ instanceId, endpointClass, view }: { instanceId: string; endpointClass: "server" | "workstation"; view: "agent" | "components" }) {
  const what = endpointClass === "server" ? "servers" : "workstations";
  // An empty list must not read as "all up to date" when the endpoints were never (or not properly) collected.
  const assurance = useQuery<{ items: AssuranceItem[] }>({ queryKey: ["/assurance"], queryFn: () => api.get("/assurance"), staleTime: 30_000 });
  const categories = view === "agent" ? ["endpoints"] : ["endpoints", "component_versions"];
  const empty = currencyEmptyState(assurance.data?.items.filter((a) => a.type_key === "trend_vision_one" && categories.includes(a.category) && (!instanceId || a.instance_id === instanceId)), assurance.isLoading, view);
  // Devices the check can say nothing about are never shown as up to date; on the component tabs their number is stated.
  const unknownParams = { instance_id: instanceId || undefined, endpoint_class: endpointClass, focus: view, state: "unknown", page_size: 1 };
  const unknown = useQuery<{ total: number }>({ queryKey: ["/security/trend-agents", unknownParams], queryFn: () => api.get("/security/trend-agents", unknownParams), enabled: view === "components" }).data?.total;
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

    { id: "components", header: "Spyware / grayware", sortKey: "components_verdict", width: 210, cell: (r) => <ComponentVerdictBadge r={r} allowance={hours(r.components_allowance_hours)} /> },
    { id: "component_versions", header: "Version", sortKey: "components_behind", width: 210, cell: (r) => <ComponentVersions r={r} /> },
    { id: "components_since", header: "First read as behind", sortKey: "components_behind_since", width: 160, cell: (r) => r.components_behind_since
      ? <Tooltip content="When S.A.M. first read this device as not being on the newest version. The allowance is counted from here."><span><RelativeTime value={r.components_behind_since} /></span></Tooltip>
      : <span className="text-fg-subtle">—</span> },
    { id: "components_updated", header: "Pattern last updated", sortKey: "components_updated_at", width: 160, cell: (r) => r.components_updated_at
      ? <Tooltip content="When this device last updated its spyware / grayware pattern, as Trend reports it."><span><RelativeTime value={r.components_updated_at} /></span></Tooltip>
      : <span className="text-fg-subtle">—</span> },
    { id: "components_read", header: "Version read", sortKey: "components_read_at", width: 130, cell: (r) => r.components_read_at
      ? <Tooltip content="When S.A.M. last read this device’s versions from Trend. Versions are read device by device every few hours; a reading more than three days old is treated as not known."><span><RelativeTime value={r.components_read_at} /></span></Tooltip>
      : <span className="text-fg-subtle">—</span> },

    // detail, off by default (Columns button)
    { id: "agent_status", header: "Agent status (Trend)", sortKey: "agent_version_status", width: 170, defaultHidden: true, cell: (r) => <span className="text-xs">{r.agent_version_status ? AGENT_STATUS[r.agent_version_status] ?? r.agent_version_status : "—"}</span> },
    { id: "agent_since", header: "Agent first seen out of date", sortKey: "agent_out_of_date_since", width: 180, defaultHidden: true, cell: (r) => r.agent_out_of_date_since ? <RelativeTime value={r.agent_out_of_date_since} /> : <span className="text-fg-subtle">—</span> },
    { id: "agent_release", header: "Agent update policy", sortKey: "agent_release", width: 140, defaultHidden: true, cell: (r) => <span className="tabular text-xs">{r.agent_release ?? "—"}</span> },
    { id: "trend_seen", header: "Last seen in Trend", sortKey: "trend_last_connected_at", width: 140, defaultHidden: true, cell: (r) => <RelativeTime value={r.trend_last_connected_at} /> },
    { id: "ninja_seen", header: "Last NinjaOne check-in", sortKey: "ninjaone_last_contact_at", width: 160, defaultHidden: true, cell: (r) => r.ninjaone_last_contact_at ? <RelativeTime value={r.ninjaone_last_contact_at} /> : <span className="text-fg-subtle">Not in NinjaOne</span> },
    { id: "class", header: "Class", sortKey: "endpoint_class", width: 110, defaultHidden: true, cell: (r) => <span className="text-xs">{r.endpoint_class ?? "—"}</span> },
    { id: "trend_components", header: "Trend’s overall component status", sortKey: "component_version", width: 240, defaultHidden: true, cell: (r) => (
      <Tooltip content="Trend’s own verdict across every pattern and engine. Shown for information only: any component can set it, so it does not decide whether the spyware / grayware pattern is out of date."><span className="text-xs">{r.component_version ? COMPONENT_STATUS[r.component_version] ?? r.component_version : "—"}</span></Tooltip>) },
  ];
  const AGENT_COLS = ["agent", "agent_version", "agent_latest", "agent_behind", "agent_status", "agent_since", "agent_release"];
  const COMPONENT_COLS = ["components", "component_versions", "components_since", "components_updated", "components_read", "trend_components"];
  const drop = new Set(view === "agent" ? COMPONENT_COLS : AGENT_COLS);
  // Exemptions: an endpoint can be left out of this check until a date. "Show: Exempt" lists the ones that are.
  const { can } = useAuth();
  const canExempt = can("policies.write");
  const [sp] = useSearchParams();
  const DEFAULTS = { hide_recent: "true", hide_offline: "true", state: "out_of_date" };
  const showing = useMemo(() => parseTableState(sp, ["agent_eol", "hide_recent", "hide_offline", "state"], { filters: DEFAULTS }).filters.state, [sp]);  // eslint-disable-line react-hooks/exhaustive-deps
  const exemptView = showing === "exempt";
  const exemptParams = { instance_id: instanceId || undefined, endpoint_class: endpointClass, focus: view, state: "exempt", page_size: 1 };
  const exemptCount = useQuery<{ total: number }>({ queryKey: ["/security/trend-agents", exemptParams], queryFn: () => api.get("/security/trend-agents", exemptParams) }).data?.total ?? 0;
  const [exempting, setExempting] = useState<{ rows: Row[]; clear: () => void } | null>(null);
  const REFRESH = ["/security/trend-agents", "/security/trend-components"];
  const kept = all.filter((c) => !drop.has(c.id));
  const columns = exemptView ? [kept[0], ...exemptionColumns<Row>(canExempt, REFRESH), ...kept.slice(1)] : kept;
  const checkName = view === "agent" ? "the agent version check" : "the spyware / grayware pattern check";
  const filters: FilterDef[] = [
    ...(view === "agent" ? [{ key: "agent_eol", label: "Agent end of life", type: "checkbox" as const, placeholder: `Only ${what} whose agent Trend reports as end of life.` }] : []),
    { key: "hide_recent", label: "Hide within allowance", type: "checkbox", placeholder: `Leave out ${what} that have been out of date for less than their allowance (set under System Settings).` },
    { key: "hide_offline", label: "Hide devices not online", type: "checkbox", placeholder: "Leave out devices that have not been online in Trend or NinjaOne recently enough to have updated. How recently is set under System Settings (“Counts as online if seen within”)." },
    { key: "state", label: "Show", type: "select", options: [{ value: "out_of_date", label: "Out of date only" },
      ...(view === "components" ? [{ value: "unknown", label: "Not known" }] : []), { value: "all", label: "Every endpoint" },
      { value: "exempt", label: "Exempt" }] },
  ];
  return (
    <>
      {view === "components" && <CollectionNote type="trend_vision_one" category="component_versions" instanceId={instanceId || undefined} what="Component versions"
        refresh={["/security/trend-agents", "/security/trend-components", "/assurance"]} />}
      <DataTable<Row> tableId={`trend-${view}-currency-${endpointClass}`} endpoint="/security/trend-agents" columns={columns} rowKey={(r) => r.id}
        baseParams={{ instance_id: instanceId || undefined, endpoint_class: endpointClass, focus: view }} filters={filters} defaultFilters={DEFAULTS}
        defaultSort="name" searchable="Search endpoint name" exportName={`sam-trend-${view}-${what}`}
        selectable={canExempt && !exemptView}
        bulkActions={(rows, clear) => <Button size="sm" onClick={() => setExempting({ rows, clear })}><CalendarClock />Exempt until…</Button>}
        emptyVariant={exemptView ? "no-records" : empty.variant} emptyTitle={exemptView ? "No endpoint is exempt" : empty.title}
        emptyBody={exemptView ? `No ${what.slice(0, -1)} is exempt from ${checkName}. To exempt one, list it (Show → Every endpoint), tick it and choose “Exempt until…”.` : empty.body} />
      {exempting && <ExemptDialog what={checkName} devices={exempting.rows.map((r) => ({ id: r.id, name: r.name }))} invalidate={REFRESH}
        scopes={[{ key: "trend_components", label: "Spyware / grayware pattern check", on: view === "components" }, { key: "trend_agent", label: "Agent version check", on: view === "agent" }]}
        onClose={() => setExempting(null)} onDone={() => { exempting.clear(); setExempting(null); }} />}
      {!exemptView && exemptCount > 0 && <p className="mt-2 text-xs text-fg-muted">{exemptCount} {exemptCount === 1 ? what.slice(0, -1) : what} {exemptCount === 1 ? "is" : "are"} exempt from {checkName} and not listed here: choose Show → Exempt to see {exemptCount === 1 ? "it" : "them"}, or open <Link className="underline" to="/exemptions">all exemptions</Link>.</p>}
      {exemptView && <p className="mt-2 text-xs text-fg-muted">These {what} are left out of {checkName} until the date shown, then checked again automatically.{canExempt ? " To exempt another, choose Show → Every endpoint, tick it and choose “Exempt until…”." : ""} Every exemption, for every check, is on the <Link className="underline" to="/exemptions">Exemptions</Link> page.</p>}
      {view === "agent"
        ? <p className="mt-2 text-2xs text-fg-subtle">
            With both “Hide” boxes ticked, this list is what raises agent issues for {what}: the list and the check use the same rules. Trend’s own status decides; a version comparison only counts against a latest version entered under <Link to="/admin/settings" className="underline">System Settings</Link>, where the allowances are set too. Hover any status or number for how it was worked out. More columns are available under Columns.
          </p>
        : <p className="mt-2 text-2xs text-fg-subtle">
            With both “Hide” boxes ticked, this list is what raises spyware / grayware issues for {what}: the list and the check use the same rules. Only the spyware / grayware pattern is monitored - a device is out of date when its version is further behind the latest than allowed, and it is reported once that has lasted longer than the allowance (both set under <Link to="/admin/settings" className="underline">System Settings</Link>). Trend’s overall component status and every other pattern or engine decide nothing here.
            {unknown ? <> <span className="text-unknown">{unknown} {unknown === 1 ? what.slice(0, -1) : what} {unknown === 1 ? "is" : "are"} not known</span> (version not read yet, not reported, or read more than three days ago) and {unknown === 1 ? "is" : "are"} not counted as up to date: choose Show → Not known to list {unknown === 1 ? "it" : "them"}.</> : null}
          </p>}
    </>
  );
}
