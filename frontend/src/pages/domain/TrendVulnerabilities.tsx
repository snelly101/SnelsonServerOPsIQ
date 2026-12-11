/**
 * The servers, or the workstations, on which Trend Vision One reports a high-risk vulnerability (score 70 and
 * above). Listed by device - open a device for its vulnerabilities - or the other way round, by vulnerability.
 */
import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DataTable, type Column, type FilterDef } from "@/components/table/DataTable";
import { parseTableState } from "@/components/table/state";
import { Button } from "@/components/ui/button";
import type { EmptyVariant } from "@/components/ui/empty-state";
import { Badge, RelativeTime } from "@/components/ui/misc";
import { Tooltip } from "@/components/ui/tooltip";
import { api, download } from "@/lib/api";
import type { Paged } from "@/lib/types";
import { collectionEmptyState, type AssuranceItem } from "./shared";

interface FixPackage { name: string; distribution: string | null; version: string | null; advisory: string | null }
interface CveRow {
  id: string; cve_id: string; risk_score: number | null; risk_level: string | null; cvss_score: number | null;
  global_exploit_activity: string | null; exploit_attempts: number | null; published_at: string | null; first_seen_at: string | null;
  affected_software: string[]; prevention_rule_count: number | null; fix_kbs: string[]; fix_packages: FixPackage[];
  affected_asset_count: number | null; in_trend_list: boolean; devices: number; open_devices: number;
  statuses: Record<string, number>; device_levels: Record<string, number>; oldest_first_seen_at: string | null;
  component_types: string[]; components: string[];
}
interface DeviceFields {
  record_id: number; device: string; asset_id: string | null; asset_name: string | null; endpoint_class: string;
  class_basis: "endpoint" | "os_name" | "unknown"; vdi: boolean; exempt: string | null; os_name: string | null; criticality: string | null;
  device_risk_score: number | null; last_scanned_at: string | null;
}
interface DeviceRow extends DeviceFields {
  id: number; vulnerabilities: number; highest_risk_score: number | null; unscored: number; actively_exploited: number;
  statuses: Record<string, number>; oldest_first_seen_at: string | null; top_cves: string[]; exploitable_cve_count: number | null;
}
interface PairRow extends DeviceFields {
  id: string; cve_id: string; risk_score: number | null; cvss_score: number | null; level: string | null; status: string | null;
  first_seen_at: string | null; component_type: string | null; components: string[]; global_exploit_activity: string | null;
  published_at: string | null; in_trend_list: boolean; fix_kbs: string[]; fix_packages: FixPackage[];
}
export interface VulnerabilitySummary {
  vulnerabilities: number; devices: number; pairs: number; min_score: number; unclassed_devices: number; unscored: number;
  vdi_hidden: number; exempt_hidden: number; resolved_hidden: number; below_min_score: number; devices_collected: number;
}

/** Trend's mitigation status as its console words it ("closed" is shown there as Remediated). */
export const STATUS_LABELS: Record<string, string> = {
  new: "New", inProgress: "In progress", closed: "Remediated", dismissed: "Dismissed", accepted: "Accepted", mitigated: "Mitigated",
};
const STATUS_ORDER = ["new", "inProgress", "accepted", "mitigated", "closed", "dismissed"];
const STATUS_CLS: Record<string, string> = {
  new: "bg-warn-soft text-warn", inProgress: "bg-accent-soft text-accent", accepted: "bg-muted text-fg-muted",
  mitigated: "bg-muted text-fg-muted", closed: "bg-ok-soft text-ok", dismissed: "border border-border text-fg-muted",
};

/**
 * Trend's "global exploit activity". Its API and its console use different words for the same level
 * (documented by Trend): API high = "Actively exploited", API medium = "High". The console's wording is shown.
 */
export function exploitActivityLabel(level: string | null | undefined): { text: string; tone: "crit" | "warn" | "muted" | "unknown" } {
  switch ((level ?? "").toLowerCase()) {
    case "high": return { text: "Actively exploited", tone: "crit" };
    case "medium": return { text: "High", tone: "warn" };
    case "low": return { text: "Low", tone: "muted" };
    default: return { text: level ? level : "Not reported", tone: "unknown" };
  }
}

/** "3 new · 1 in progress": how the affected devices stand, most pressing first. A status Trend did not report is said. */
export function statusSummary(statuses: Record<string, number>): string {
  const known = STATUS_ORDER.filter((s) => statuses[s]).map((s) => `${statuses[s]} ${STATUS_LABELS[s].toLowerCase()}`);
  const other = Object.entries(statuses).filter(([s, n]) => n && !STATUS_ORDER.includes(s))
    .map(([s, n]) => `${n} ${s === "not reported" ? "status not reported" : s}`);
  return [...known, ...other].join(" · ") || "—";
}

/**
 * What an empty list on these tabs means. "No high-risk vulnerabilities" is only said when the
 * vulnerability data was collected, completely and recently; otherwise the reason there is nothing to show is given.
 */
export function vulnerabilityEmptyState(rel: AssuranceItem[] | undefined, what: string, loading = false): { variant: EmptyVariant; title?: string; body?: ReactNode } {
  if (rel === undefined) {
    return loading ? { variant: "no-records", title: "Nothing listed", body: "Checking the state of the Trend vulnerability collection…" }
      : { variant: "no-records", title: "Nothing listed", body: "The state of the Trend vulnerability collection could not be read, so this is not confirmation that there are no high-risk vulnerabilities." };
  }
  const e = collectionEmptyState(rel, true);
  if (!e.collected) {
    return e.variant === "collection-failed"
      ? { variant: "collection-failed", title: "The vulnerability collection failed",
          body: "Nothing has been collected, so this is not confirmation that there are no vulnerabilities. Trend needs credits allocated to Cyber Risk Exposure Management, and the API key’s role needs Dashboards & Reports → Reports (View, Configure and download). The reason is on the collection run under Administration → Integrations." }
      : e;
  }
  const doubt = rel.find((a) => a.status === "stale") ? "is out of date (stale)" : rel.find((a) => a.status === "partial") ? "was incomplete" : null;
  if (doubt) {
    return { variant: "no-records", title: "Nothing listed – but the collection cannot be relied on",
      body: `The latest collection of Trend vulnerabilities ${doubt}, so an empty list is not confirmation that there are none. See the data assurance status above.` };
  }
  return { variant: "no-records", title: "No high-risk vulnerabilities",
    body: `Trend reports no vulnerability scoring 70 or more on ${what} in the current view. Untick “Hide remediated and dismissed” to include those.` };
}

/** "12 servers with 30 high-risk vulnerabilities between them": the line above either list. */
export function countLine(s: Pick<VulnerabilitySummary, "devices" | "vulnerabilities">, what: "servers" | "workstations"): string {
  const one = what.slice(0, -1);
  return `${s.devices} ${s.devices === 1 ? one : what} with ${s.vulnerabilities} high-risk vulnerabilit${s.vulnerabilities === 1 ? "y" : "ies"}${s.devices > 1 ? " between them" : ""} in the current view.`;
}

/** A line above the list when rows are shown but the collection behind them is not in good order. */
export function collectionCaveat(rel: AssuranceItem[] | undefined): string | null {
  if (!rel?.length) return null;
  if (rel.some((a) => a.status === "failed")) return "The latest collection of Trend vulnerabilities failed. What is listed is from the last collection that succeeded, and may be out of date.";
  if (rel.some((a) => a.status === "partial")) return "The latest collection of Trend vulnerabilities was incomplete. The list may be missing devices or vulnerabilities; nothing has been treated as resolved.";
  if (rel.some((a) => a.status === "stale")) return "The Trend vulnerability data is out of date (stale): no collection has succeeded recently.";
  return null;
}

function Score({ r }: { r: { risk_score: number | null; in_trend_list?: boolean } }) {
  if (r.risk_score === null || r.risk_score === undefined) {
    return <Tooltip content={r.in_trend_list === false
      ? "Trend rates this CVE high on a device, but it is not in Trend’s list of high-risk vulnerabilities, so no score is known. A missing score is not a low score."
      : "Trend did not report a score for this CVE. A missing score is not a low score."}>
      <span className="text-xs text-unknown">not reported</span></Tooltip>;
  }
  const cls = r.risk_score >= 90 ? "bg-crit-soft text-crit" : r.risk_score >= 70 ? "bg-warn-soft text-warn" : "bg-muted text-fg-muted";
  return <Tooltip content="Trend’s risk score for this vulnerability (0–100), the highest across all of your affected assets. 70 and above is Trend’s high band. Shown in Trend’s console as the vulnerability impact score.">
    <span><Badge className={`${cls} tabular`}>{r.risk_score}</Badge></span></Tooltip>;
}

function CveLink({ id }: { id: string }) {
  return <a href={`https://nvd.nist.gov/vuln/detail/${encodeURIComponent(id)}`} target="_blank" rel="noreferrer noopener" onClick={(e) => e.stopPropagation()}
    className="tabular font-medium text-accent hover:underline" title="Open this CVE in the US National Vulnerability Database (new tab)">{id}</a>;
}

function ExploitActivity({ level }: { level: string | null }) {
  const e = exploitActivityLabel(level);
  return <Tooltip content="How often attackers are exploiting this vulnerability worldwide, as Trend rates it."><span className={e.tone === "crit" ? "text-xs font-medium text-crit" : e.tone === "warn" ? "text-xs text-warn" : e.tone === "unknown" ? "text-xs text-unknown" : "text-xs text-fg-muted"}>{e.text}</span></Tooltip>;
}

function StatusBadge({ status }: { status: string | null }) {
  return <Badge className={STATUS_CLS[status ?? ""] ?? "border border-border text-fg-muted"}>{status ? STATUS_LABELS[status] ?? status : "Not reported"}</Badge>;
}

function DeviceName({ d }: { d: DeviceFields }) {
  return (
    <>
      {d.asset_id
        ? <Link to={`/assets/${d.asset_id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-accent hover:underline" title="Open the unified asset">{d.asset_name || d.device}</Link>
        : <Link to={`/records/${d.record_id}`} onClick={(e) => e.stopPropagation()} className="font-medium hover:underline" title="Not matched to an endpoint in the Trend inventory - opens the Trend vulnerability record">{d.device}</Link>}
      {d.class_basis === "os_name" && <Tooltip content="This device matches no endpoint in the Trend inventory. Its class (server or workstation) was taken from the operating system Trend reports for it."><span className="ml-1.5 text-xs text-fg-subtle">class from OS</span></Tooltip>}
      {d.class_basis === "unknown" && <Tooltip content="Nothing establishes whether this is a server or a workstation: it matches no endpoint in the Trend inventory and Trend reported no operating system for it. It is listed with workstations so that it is not left out."><span className="ml-1.5 text-xs text-unknown">class not known</span></Tooltip>}
      {d.exempt && <Tooltip content={`Exempt (${d.exempt}). Shown because “Hide exempt devices” is not ticked.`}><span className="ml-1.5 text-xs text-fg-subtle">exempt</span></Tooltip>}
    </>);
}

function Fix({ r }: { r: { fix_kbs: string[]; fix_packages: FixPackage[] } }) {
  const parts = [...r.fix_kbs, ...r.fix_packages.map((p) => `${p.name}${p.version ? ` ≥ ${p.version}` : ""}`)];
  if (!parts.length) return <Tooltip content="Trend listed no update for this CVE on the devices collected. That is not confirmation that no fix exists."><span className="text-fg-subtle">—</span></Tooltip>;
  const tip = (
    <div className="space-y-0.5 text-left">
      {r.fix_kbs.length > 0 && <div>Windows updates that include the fix (any one that applies to the device’s version): {r.fix_kbs.join(", ")}</div>}
      {r.fix_packages.map((p) => <div key={`${p.name}-${p.distribution}-${p.version}`}>{p.distribution ? `${p.distribution}: ` : ""}{p.name}{p.version ? ` ${p.version} or later` : ""}{p.advisory ? ` (${p.advisory})` : ""}</div>)}
    </div>);
  return <Tooltip content={tip}><span className="tabular text-xs">{parts.slice(0, 2).join(", ")}{parts.length > 2 ? ` +${parts.length - 2}` : ""}</span></Tooltip>;
}

function Devices({ cve, endpointClass, instanceId, filters }: { cve: CveRow; endpointClass: string; instanceId: string; filters: Record<string, string> }) {
  const SHOWN = 200;
  const params = { cve_id: cve.cve_id, endpoint_class: endpointClass, instance_id: instanceId || undefined, page_size: SHOWN, sort: "device",
    hide_resolved: filters.hide_resolved, hide_exempt: filters.hide_exempt, min_score: 0 };
  const q = useQuery<Paged<PairRow>>({ queryKey: ["/security/trend-vulnerabilities/devices", params], queryFn: () => api.get("/security/trend-vulnerabilities/devices", params) });
  if (q.isLoading) return <p className="text-xs text-fg-muted">Loading the affected devices…</p>;
  if (q.isError || !q.data) return <p className="text-xs text-crit">The affected devices could not be loaded.</p>;
  const rows = q.data.items;
  return (
    <div className="space-y-2">
      {cve.affected_software.length > 0 && <p className="text-xs text-fg-muted">Affected software (Trend): {cve.affected_software.join(", ")}</p>}
      <table className="w-full text-xs">
        <thead><tr className="text-left text-fg-muted">
          <th className="py-1 pr-3 font-medium">Device</th><th className="py-1 pr-3 font-medium">Status</th><th className="py-1 pr-3 font-medium">Risk on this device</th>
          <th className="py-1 pr-3 font-medium">First seen on it</th><th className="py-1 pr-3 font-medium">Affects</th><th className="py-1 pr-3 font-medium">Operating system</th>
          <th className="py-1 font-medium">Last scanned</th>
        </tr></thead>
        <tbody>
          {rows.map((d) => (
            <tr key={d.id} className="border-t border-border/60">
              <td className="py-1 pr-3"><DeviceName d={d} /></td>
              <td className="py-1 pr-3"><StatusBadge status={d.status} /></td>
              <td className="py-1 pr-3">{d.level ?? <span className="text-unknown">not reported</span>}</td>
              <td className="py-1 pr-3">{d.first_seen_at ? <RelativeTime value={d.first_seen_at} /> : <span className="text-fg-subtle">—</span>}</td>
              <td className="py-1 pr-3">{[d.component_type, d.components.slice(0, 3).join(", ")].filter(Boolean).join(": ") || "—"}</td>
              <td className="py-1 pr-3">{d.os_name ?? <span className="text-fg-subtle">—</span>}</td>
              <td className="py-1">{d.last_scanned_at ? <RelativeTime value={d.last_scanned_at} /> : <span className="text-fg-subtle">—</span>}</td>
            </tr>))}
        </tbody>
      </table>
      {q.data.total > rows.length && <p className="text-xs text-fg-muted">Showing the first {rows.length} of {q.data.total} devices. Use “Export every device and vulnerability” above for all of them.</p>}
      {rows.length === 0 && <p className="text-xs text-fg-muted">No device matches the current filters.</p>}
    </div>
  );
}

/** The vulnerabilities of one device, worst first: what is shown when a device row is opened. */
function DeviceVulnerabilities({ device, endpointClass, instanceId, filters }: { device: DeviceRow; endpointClass: string; instanceId: string; filters: Record<string, string> }) {
  const SHOWN = 200;
  const params = { record_id: device.record_id, endpoint_class: endpointClass, instance_id: instanceId || undefined, page_size: SHOWN, sort: "-risk_score",
    hide_resolved: filters.hide_resolved, hide_exempt: filters.hide_exempt, min_score: filters.min_score };
  const q = useQuery<Paged<PairRow>>({ queryKey: ["/security/trend-vulnerabilities/devices", params], queryFn: () => api.get("/security/trend-vulnerabilities/devices", params) });
  if (q.isLoading) return <p className="text-xs text-fg-muted">Loading this device’s vulnerabilities…</p>;
  if (q.isError || !q.data) return <p className="text-xs text-crit">This device’s vulnerabilities could not be loaded.</p>;
  const rows = q.data.items;
  return (
    <div className="space-y-2">
      <table className="w-full text-xs">
        <thead><tr className="text-left text-fg-muted">
          <th className="py-1 pr-3 font-medium">Vulnerability</th><th className="py-1 pr-3 font-medium">Risk score</th><th className="py-1 pr-3 font-medium">CVSS</th>
          <th className="py-1 pr-3 font-medium">Exploit activity</th><th className="py-1 pr-3 font-medium">Status</th><th className="py-1 pr-3 font-medium">First seen on this device</th>
          <th className="py-1 pr-3 font-medium">Affects</th><th className="py-1 font-medium">Fix</th>
        </tr></thead>
        <tbody>
          {rows.map((v) => (
            <tr key={v.id} className="border-t border-border/60">
              <td className="py-1 pr-3"><CveLink id={v.cve_id} /></td>
              <td className="py-1 pr-3"><Score r={v} /></td>
              <td className="py-1 pr-3 tabular">{v.cvss_score ?? <span className="text-fg-subtle">—</span>}</td>
              <td className="py-1 pr-3"><ExploitActivity level={v.global_exploit_activity} /></td>
              <td className="py-1 pr-3"><StatusBadge status={v.status} /></td>
              <td className="py-1 pr-3">{v.first_seen_at ? <RelativeTime value={v.first_seen_at} /> : <span className="text-fg-subtle">—</span>}</td>
              <td className="py-1 pr-3">{[v.component_type, v.components.slice(0, 3).join(", ")].filter(Boolean).join(": ") || "—"}</td>
              <td className="py-1"><Fix r={v} /></td>
            </tr>))}
        </tbody>
      </table>
      {q.data.total > rows.length && <p className="text-xs text-fg-muted">Showing the worst {rows.length} of {q.data.total}. Use “Export every device and vulnerability” above for all of them.</p>}
      {rows.length === 0 && <p className="text-xs text-fg-muted">No vulnerability on this device matches the current filters.</p>}
    </div>
  );
}

const FILTER_KEYS = ["hide_resolved", "hide_exempt", "min_score"];
// Exempt devices are left out unless asked for, as they are from the checks and the tiles elsewhere.
const DEFAULT_FILTERS = { hide_resolved: "true", hide_exempt: "true", min_score: "70" };

export function TrendVulnerabilities({ instanceId, endpointClass }: { instanceId: string; endpointClass: "server" | "workstation" }) {
  const what = endpointClass === "server" ? "servers" : "workstations";
  // An empty list must not read as "no vulnerabilities" when the data was never (or not properly) collected.
  const assurance = useQuery<{ items: AssuranceItem[] }>({ queryKey: ["/assurance"], queryFn: () => api.get("/assurance"), staleTime: 30_000 });
  const rel = assurance.data?.items.filter((a) => a.type_key === "trend_vision_one" && a.category === "vulnerabilities" && (!instanceId || a.instance_id === instanceId));
  const empty = vulnerabilityEmptyState(rel, what, assurance.isLoading);
  const caveat = collectionCaveat(rel);

  // Listed by device unless the address says otherwise. The table keeps its filters in the address too; the opened
  // rows, the counts and the full export follow the same ones.
  const [sp, setSp] = useSearchParams();
  const byCve = sp.get("by") === "cve";
  const listBy = (cve: boolean) => {
    const next = new URLSearchParams(sp);
    if (cve) next.set("by", "cve"); else next.delete("by");
    for (const k of ["sort", "page"]) next.delete(k);  // the two lists have different columns: start each at its own default order
    setSp(next, { replace: true });
  };
  const state = useMemo(() => parseTableState(sp, FILTER_KEYS, { filters: DEFAULT_FILTERS }), [sp]);
  const baseParams = { instance_id: instanceId || undefined, endpoint_class: endpointClass };
  const endpoint = byCve ? "/security/trend-vulnerabilities" : "/security/trend-vulnerabilities/by-device";
  const summaryParams = { ...baseParams, ...state.filters, q: state.q || undefined, page_size: 1 };
  const summary = useQuery<{ summary: VulnerabilitySummary }>({ queryKey: [endpoint, summaryParams], queryFn: () => api.get(endpoint, summaryParams) }).data?.summary;
  const [exporting, setExporting] = useState(false);
  const exportPairs = async () => {
    setExporting(true);
    try {
      await download("/security/trend-vulnerabilities/devices", { ...baseParams, ...state.filters, q: state.q || undefined, format: "csv" }, `opsiq-trend-${what}-and-vulnerabilities.csv`);
    } finally {
      setExporting(false);
    }
  };

  const none = <span className="text-fg-subtle">—</span>;
  const deviceColumns: Column<DeviceRow>[] = [
    { id: "device", header: endpointClass === "server" ? "Server" : "Workstation", sortKey: "device", pinned: true, minWidth: 250, cell: (r) => <DeviceName d={r} /> },
    { id: "count", header: "Vulnerabilities", sortKey: "vulnerabilities", width: 130, align: "right", cell: (r) => (
      <Tooltip content={`High-risk vulnerabilities Trend reports on this device in the current view. Open the row to see them.${r.top_cves.length ? ` Worst: ${r.top_cves.join(", ")}.` : ""}`}><span className="tabular font-medium">{r.vulnerabilities}</span></Tooltip>) },
    { id: "highest", header: "Highest score", sortKey: "highest_risk_score", width: 170, cell: (r) => r.highest_risk_score === null
      ? <Tooltip content="Trend reported no score for any of this device’s vulnerabilities. A missing score is not a low score."><span className="text-xs text-unknown">not reported</span></Tooltip>
      : <><Score r={{ risk_score: r.highest_risk_score }} />{r.unscored > 0 && <Tooltip content={`${r.unscored} of this device’s vulnerabilities have no score from Trend.`}><span className="ml-1.5 text-xs text-unknown">+{r.unscored} unscored</span></Tooltip>}</> },
    { id: "exploited", header: "Actively exploited", sortKey: "actively_exploited", width: 150, align: "right", cell: (r) => (
      <Tooltip content="How many of these vulnerabilities Trend rates as actively exploited worldwide."><span className={r.actively_exploited ? "tabular font-medium text-crit" : "tabular text-fg-muted"}>{r.actively_exploited}</span></Tooltip>) },
    { id: "status", header: "Status", width: 210, cell: (r) => <span className="text-xs text-fg-muted">{statusSummary(r.statuses)}</span> },
    { id: "first_seen", header: "Longest exposed since", sortKey: "oldest_first_seen_at", width: 170, cell: (r) => r.oldest_first_seen_at
      ? <Tooltip content="When Trend first saw the oldest of these vulnerabilities on this device."><span><RelativeTime value={r.oldest_first_seen_at} /></span></Tooltip> : none },
    { id: "os", header: "Operating system", sortKey: "os_name", width: 220, cell: (r) => r.os_name ? <span className="text-xs">{r.os_name}</span> : none },
    { id: "scanned", header: "Last scanned", sortKey: "last_scanned_at", width: 130, cell: (r) => r.last_scanned_at
      ? <Tooltip content="When Trend last assessed this device for vulnerabilities."><span><RelativeTime value={r.last_scanned_at} /></span></Tooltip> : none },

    // detail, off by default (Columns button)
    { id: "criticality", header: "Criticality (Trend)", sortKey: "criticality", width: 150, defaultHidden: true, cell: (r) => r.criticality ? <span className="text-xs">{r.criticality}</span> : none },
    { id: "device_risk", header: "Device risk score (Trend)", sortKey: "device_risk_score", width: 190, align: "right", defaultHidden: true, cell: (r) => r.device_risk_score ?? none },
    { id: "trend_count", header: "Highly exploitable CVEs (Trend, all levels)", sortKey: "exploitable_cve_count", width: 280, align: "right", defaultHidden: true, cell: (r) => r.exploitable_cve_count ?? none },
  ];
  const cveColumns: Column<CveRow>[] = [
    { id: "cve", header: "Vulnerability", sortKey: "cve_id", pinned: true, minWidth: 150, cell: (r) => <CveLink id={r.cve_id} /> },
    { id: "score", header: "Risk score", sortKey: "risk_score", width: 110, cell: (r) => <Score r={r} /> },
    { id: "cvss", header: "CVSS", sortKey: "cvss_score", width: 80, align: "right", cell: (r) => r.cvss_score ?? none },
    { id: "exploit", header: "Exploit activity", sortKey: "global_exploit_activity", width: 150, cell: (r) => <ExploitActivity level={r.global_exploit_activity} /> },
    { id: "devices", header: endpointClass === "server" ? "Servers affected" : "Workstations affected", sortKey: "devices", width: 160, align: "right", cell: (r) => (
      <Tooltip content={`${r.devices} ${what} on which Trend rates this vulnerability high. Open the row to see them.`}><span className="tabular font-medium">{r.devices}</span></Tooltip>) },
    { id: "status", header: "Status on those devices", width: 220, cell: (r) => <span className="text-xs text-fg-muted">{statusSummary(r.statuses)}</span> },
    { id: "first_seen", header: "Longest exposed since", sortKey: "oldest_first_seen_at", width: 170, cell: (r) => r.oldest_first_seen_at
      ? <Tooltip content={`When Trend first saw this vulnerability on any of these ${what}.`}><span><RelativeTime value={r.oldest_first_seen_at} /></span></Tooltip> : none },
    { id: "affects", header: "Affects", width: 220, cell: (r) => <span className="text-xs">{[r.component_types.join(" / "), r.components.slice(0, 2).join(", ")].filter(Boolean).join(": ") || "—"}</span> },
    { id: "fix", header: "Fix", width: 190, cell: (r) => <Fix r={r} /> },

    // detail, off by default (Columns button)
    { id: "published", header: "Published", sortKey: "published_at", width: 130, defaultHidden: true, cell: (r) => r.published_at ? <RelativeTime value={r.published_at} /> : none },
    { id: "attempts", header: "Exploit attempts seen", sortKey: "exploit_attempts", width: 170, align: "right", defaultHidden: true, cell: (r) => r.exploit_attempts ?? none },
    { id: "trend_first_seen", header: "First seen anywhere (Trend)", sortKey: "first_seen_at", width: 200, defaultHidden: true, cell: (r) => r.first_seen_at ? <RelativeTime value={r.first_seen_at} /> : none },
    { id: "trend_assets", header: "Assets affected (Trend, all kinds)", sortKey: "affected_asset_count", width: 230, align: "right", defaultHidden: true, cell: (r) => r.affected_asset_count ?? none },
    { id: "rules", header: "Trend prevention rules", sortKey: "prevention_rule_count", width: 180, align: "right", defaultHidden: true, cell: (r) => r.prevention_rule_count ?? none },
  ];
  const filters: FilterDef[] = [
    { key: "hide_resolved", label: "Hide remediated and dismissed", type: "checkbox", placeholder: "Leave out vulnerabilities whose status in Trend is Remediated or Dismissed. Accepted and Mitigated ones stay listed: the vulnerability is still there." },
    { key: "hide_exempt", label: "Hide exempt devices", type: "checkbox", placeholder: "Leave out devices you have excluded - retired, test system, specialist device, no endpoint protection required, or excluded from these lists by name - and VDI desktops, which are exempt from every Trend check. Untick to see them, each marked exempt." },
    { key: "min_score", label: "Score", type: "select", options: [{ value: "70", label: "70 and above" }, { value: "80", label: "80 and above" }, { value: "90", label: "90 and above" }] },
  ];
  const notes: string[] = [];
  if (summary) {
    if (summary.unclassed_devices) notes.push(`${summary.unclassed_devices} device${summary.unclassed_devices === 1 ? " is" : "s are"} listed here although nothing establishes whether ${summary.unclassed_devices === 1 ? "it is a server or a workstation" : "they are servers or workstations"}.`);
    if (summary.unscored) notes.push(`${summary.unscored} vulnerabilit${summary.unscored === 1 ? "y has" : "ies have"} no score from Trend and ${summary.unscored === 1 ? "is" : "are"} listed whatever the score filter.`);
    if (summary.resolved_hidden) notes.push(`${summary.resolved_hidden} remediated or dismissed finding${summary.resolved_hidden === 1 ? " is" : "s are"} hidden.`);
    if (summary.exempt_hidden) notes.push(`${summary.exempt_hidden} exempt device${summary.exempt_hidden === 1 ? " is" : "s are"} hidden (excluded by an engineer, or a VDI desktop).`);
    if (summary.below_min_score) notes.push(`${summary.below_min_score} vulnerabilit${summary.below_min_score === 1 ? "y scores" : "ies score"} below ${summary.min_score} and ${summary.below_min_score === 1 ? "is" : "are"} not shown.`);
  }
  const toolbar = <Button variant="ghost" size="sm" onClick={exportPairs} loading={exporting} title="One row per device and vulnerability, with the current filters"><Download /> Export every device and vulnerability</Button>;
  const shared = { baseParams, filters, defaultFilters: DEFAULT_FILTERS, emptyVariant: empty.variant, emptyTitle: empty.title, emptyBody: empty.body, toolbar };
  return (
    <>
      {caveat && <p role="status" className="mb-2 rounded border border-warn/40 bg-warn-soft px-3 py-2 text-xs text-warn">{caveat}</p>}
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-fg-muted">{summary && summary.devices > 0 ? countLine(summary, what) : " "}</p>
        <div role="group" aria-label="List by" className="flex items-center gap-1 text-xs">
          <span className="text-fg-muted">List by</span>
          <Button size="sm" variant={byCve ? "ghost" : "primary"} aria-pressed={!byCve} onClick={() => listBy(false)}>Device</Button>
          <Button size="sm" variant={byCve ? "primary" : "ghost"} aria-pressed={byCve} onClick={() => listBy(true)}>Vulnerability</Button>
        </div>
      </div>
      {byCve
        ? <DataTable<CveRow> key="cve" tableId={`trend-vulnerabilities-${endpointClass}`} endpoint={endpoint} columns={cveColumns} rowKey={(r) => r.id} {...shared}
            defaultSort="-risk_score" searchable="Search CVE, software or device" exportName={`opsiq-trend-vulnerabilities-${what}`}
            renderExpanded={(r) => <Devices cve={r} endpointClass={endpointClass} instanceId={instanceId} filters={state.filters} />} />
        : <DataTable<DeviceRow> key="device" tableId={`trend-vulnerable-devices-${endpointClass}`} endpoint={endpoint} columns={deviceColumns} rowKey={(r) => r.id} {...shared}
            defaultSort="-vulnerabilities" searchable="Search device, CVE or software" exportName={`opsiq-trend-vulnerable-${what}`}
            renderExpanded={(r) => <DeviceVulnerabilities device={r} endpointClass={endpointClass} instanceId={instanceId} filters={state.filters} />} />}
      <p className="mt-2 text-2xs text-fg-subtle">
        A {what.slice(0, -1)} is listed when Trend Vision One rates at least one vulnerability on it high risk; open a row for the detail. The score is Trend’s own (0–100; 70 and above is its high band) and is given per vulnerability -
        the highest across all of your assets - not per device. Whether a device is a server or a workstation comes from the Trend endpoint inventory, or failing that from its operating system. Medium and low risk vulnerabilities are not collected.
        {notes.length > 0 && <> {notes.join(" ")}</>}
      </p>
    </>
  );
}
