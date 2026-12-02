/** Unified inventory table (canonical assets) - shared by the inventory, unmatched and device-type views. */
import { useMemo, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { DataTable, type Column, type FilterDef, type QuickFilter } from "@/components/table/DataTable";
import { Badge, RelativeTime } from "@/components/ui/misc";
import { StateCount } from "@/components/ui/status";
import { useIntegrationNames } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { ASSET_TYPE_LABELS, assetTypeLabel, Dash } from "../domain/shared";

export interface AssetSource { type: string; record_id: number; last_seen_at: string; missing: boolean }
export interface AssetRow {
  id: string; ref: string; asset_type: string; display_name: string; status: string; group_labels: string[];
  attributes: Record<string, any>; match_confidence: number | null; created_at: string; updated_at: string;
  sources: AssetSource[]; open_issues: number;
}

const SHORT: Record<string, string> = {
  vmware_vcenter: "VMware", veeam_vbr: "Veeam", ninjaone: "NinjaOne", microsoft_intune: "Intune", microsoft_entra: "Entra", microsoft_365: "M365",
  trend_vision_one: "Trend", watchguard_cloud: "WatchGuard", fortinet_fortigate: "Fortinet",
};
export const shortName = (t: string, names: Record<string, string>) => SHORT[t] ?? names[t] ?? t;

/** One badge per source platform; a struck-through badge means the platform no longer returns the record. */
export function SourceBadges({ sources, names }: { sources: AssetSource[]; names: Record<string, string> }) {
  const by = new Map<string, AssetSource[]>();
  for (const s of sources) by.set(s.type, [...(by.get(s.type) ?? []), s]);
  if (!by.size) return <Dash />;
  return (
    <span className="flex flex-wrap gap-1">
      {Array.from(by.entries()).sort().map(([t, list]) => {
        const allMissing = list.every((s) => s.missing);
        return <Badge key={t} tone={allMissing ? "outline" : "accent"} className={cn(allMissing && "line-through opacity-70")}
          title={`${names[t] ?? t}${list.length > 1 ? ` (${list.length} records)` : ""}${allMissing ? " - no longer returned by this source" : ""}`}>{shortName(t, names)}{list.length > 1 ? ` ×${list.length}` : ""}</Badge>;
      })}
    </span>
  );
}

export function confidenceLabel(c: number | null | undefined): ReactNode {
  if (c === null || c === undefined) return <span className="text-fg-subtle" title="Single source or not yet correlated">—</span>;
  return <span className="tabular" title="Lowest confidence among the matches that make up this asset">{Math.round(c * 100)}%</span>;
}

export function AssetTable({ tableId, baseParams, quickFilters, typeOptions, emptyTitle, emptyBody, exportName = "opsiq-assets" }: {
  tableId: string; baseParams?: Record<string, unknown>; quickFilters?: QuickFilter[]; typeOptions?: string[]; emptyTitle?: string; emptyBody?: ReactNode; exportName?: string;
}) {
  const names = useIntegrationNames();
  const navigate = useNavigate();
  const columns: Column<AssetRow>[] = useMemo(() => [
    { id: "name", header: "Asset", sortKey: "display_name", pinned: true, minWidth: 220, cell: (r) => (
      <span className="flex items-center gap-1.5 min-w-0"><Link to={`/assets/${r.id}`} className="font-medium hover:underline truncate" onClick={(e) => e.stopPropagation()}>{r.display_name || r.ref}</Link>
        {r.status !== "active" && <Badge tone="outline">{r.status === "absent" ? "no longer in any source" : r.status}</Badge>}</span>) },
    { id: "ref", header: "OpsIQ ID", sortKey: "ref", width: 100, defaultHidden: true, cell: (r) => <span className="tabular text-xs text-fg-muted">{r.ref}</span> },
    { id: "type", header: "Type", sortKey: "asset_type", width: 140, cell: (r) => assetTypeLabel(r.asset_type) },
    { id: "sources", header: "Sources", width: 240, cell: (r) => <SourceBadges sources={r.sources} names={names} /> },
    { id: "issues", header: "Open issues", width: 100, align: "right", cell: (r) => (r.open_issues ? <Link to={`/issues?state=active&asset_id=${r.id}`} onClick={(e) => e.stopPropagation()}><StateCount state="warning" count={r.open_issues} /></Link> : <span className="text-fg-subtle tabular">0</span>) },
    { id: "confidence", header: "Match confidence", sortKey: "match_confidence", width: 130, align: "right", cell: (r) => confidenceLabel(r.match_confidence) },
    { id: "os", header: "Operating system", sortKey: "attr.os_name", width: 190, cell: (r) => r.attributes.os_name ?? <Dash /> },
    { id: "os_version", header: "OS version", sortKey: "attr.os_version", width: 130, defaultHidden: true, cell: (r) => r.attributes.os_version ?? <Dash /> },
    { id: "serial", header: "Serial number", sortKey: "attr.serial_number", width: 150, cell: (r) => r.attributes.serial_number ? <span className="font-mono text-xs">{r.attributes.serial_number}</span> : <Dash /> },
    { id: "model", header: "Model", sortKey: "attr.model", width: 150, defaultHidden: true, cell: (r) => r.attributes.model ?? <Dash /> },
    { id: "compliance", header: "Compliance", sortKey: "attr.compliance_state", width: 120, defaultHidden: true, cell: (r) => r.attributes.compliance_state ?? <Dash /> },
    { id: "protection", header: "Protection", sortKey: "attr.protection_status", width: 120, defaultHidden: true, cell: (r) => r.attributes.protection_status ?? <Dash /> },
    { id: "user", header: "Primary user", sortKey: "attr.primary_user", width: 180, defaultHidden: true, cell: (r) => r.attributes.primary_user ?? <Dash /> },
    { id: "contact", header: "Last contact", sortKey: "attr.last_contact_at", width: 120, cell: (r) => <RelativeTime value={r.attributes.last_contact_at} empty="—" /> },
    { id: "groups", header: "Groups", width: 150, defaultHidden: true, cell: (r) => (r.group_labels.length ? r.group_labels.join(", ") : <Dash />) },
    { id: "updated", header: "Updated", sortKey: "updated_at", width: 110, defaultHidden: true, cell: (r) => <RelativeTime value={r.updated_at} /> },
  ], [names]);
  const intOptions = Object.entries(names).map(([value, label]) => ({ value, label }));
  const filters: FilterDef[] = [
    { key: "asset_type", label: "Asset type", type: "select", options: (typeOptions ?? Object.keys(ASSET_TYPE_LABELS)).map((v) => ({ value: v, label: ASSET_TYPE_LABELS[v] ?? v })) },
    { key: "has", label: "Present in", type: "select", options: intOptions },
    { key: "missing", label: "Missing from", type: "select", options: intOptions },
    { key: "status", label: "Status", type: "select", options: [{ value: "active", label: "Active" }, { value: "absent", label: "No longer in any source" }, { value: "retired", label: "Retired" }, { value: "merged", label: "Merged" }] },
    { key: "group", label: "Group", type: "text", placeholder: "Group label" },
    { key: "same_name", label: "Same name only", type: "checkbox", placeholder: "Show only assets that share their name with another asset - possible duplicates. Names are compared ignoring case and any domain suffix." },
  ];
  return (
    <DataTable<AssetRow> tableId={tableId} endpoint="/assets" columns={columns} rowKey={(r) => r.id} baseParams={baseParams} filters={filters} quickFilters={quickFilters}
      defaultFilters={{ status: "active" }} defaultSort="display_name" searchable="Search hostname, serial number or any identifier" exportName={exportName}
      onRowClick={(r) => navigate(`/assets/${r.id}`)} emptyTitle={emptyTitle ?? "No assets in the inventory"}
      emptyBody={emptyBody ?? "Assets appear here once an integration has collected device inventory. Nothing is created from demonstration or assumed data."} />
  );
}
