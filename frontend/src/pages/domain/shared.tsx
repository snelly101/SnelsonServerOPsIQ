/**
 * Shared building blocks for the record-driven domain pages (Infrastructure / Security / Modern Workplace).
 * Columns are declared against attribute names that the connectors really emit; a value the source
 * did not provide renders as "—" (never as a guessed default).
 */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { Column, FilterDef, QuickFilter } from "@/components/table/DataTable";
import type { EmptyVariant } from "@/components/ui/empty-state";
import { Badge, RelativeTime } from "@/components/ui/misc";
import { formatDateTime, formatNumber, titleCase } from "@/lib/utils";

export interface Rec {
  id: number;
  instance_id: string;
  instance_name: string;
  integration_type: string;
  category: string;
  kind: string;
  source_id: string;
  name: string;
  asset_type: string | null;
  identifiers: Record<string, string>;
  attributes: Record<string, any>;
  source_url: string | null;
  first_seen_at: string;
  last_seen_at: string;
  last_changed_at: string;
  missing_since: string | null;
  asset_id: string | null;
  match_excluded: boolean;
}

export const ASSET_TYPE_LABELS: Record<string, string> = {
  windows_laptop: "Windows laptop", windows_desktop: "Windows desktop", physical_server: "Server", virtual_machine: "Virtual machine",
  vmware_host: "VMware host", iphone: "iPhone", ipad: "iPad", firewall: "Firewall", network_device: "Network device",
  storage_system: "Storage system", cloud_workload: "Cloud workload", other: "Other",
};
export const assetTypeLabel = (t?: string | null) => (t ? ASSET_TYPE_LABELS[t] ?? titleCase(t) : "—");

export function formatBytes(n?: number | null): string {
  if (n === null || n === undefined || isNaN(Number(n))) return "—";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let v = Number(n), i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

export function getPath(obj: Record<string, any> | undefined, path: string): any {
  let cur: any = obj;
  for (const p of path.split(".")) {
    if (cur === null || cur === undefined || typeof cur !== "object") return undefined;
    cur = cur[p];
  }
  return cur;
}

export const Dash = () => <span className="text-fg-subtle" title="Not provided by the source">—</span>;

export type CellType = "text" | "num" | "pct" | "bytes" | "bool" | "date" | "rel" | "list" | "enum" | "mb";

export function renderValue(v: any, type: CellType = "text"): ReactNode {
  if (v === null || v === undefined || v === "") return <Dash />;
  switch (type) {
    case "num": return <span className="tabular">{typeof v === "number" ? formatNumber(v) : String(v)}</span>;
    case "pct": return <span className="tabular">{typeof v === "number" ? `${Math.round(v * 10) / 10}%` : String(v)}</span>;
    case "bytes": return <span className="tabular">{formatBytes(v)}</span>;
    case "mb": return <span className="tabular">{formatBytes(Number(v) * 1024 * 1024)}</span>;
    case "bool": return v === true ? "Yes" : v === false ? "No" : String(v);
    case "date": return <span className="whitespace-nowrap text-xs">{formatDateTime(String(v))}</span>;
    case "rel": return <RelativeTime value={String(v)} />;
    case "list": return Array.isArray(v) ? (v.length ? v.map((x) => (typeof x === "object" ? JSON.stringify(x) : String(x))).join(", ") : <Dash />) : String(v);
    case "enum": return <Badge tone="outline">{String(v)}</Badge>;
    default: return typeof v === "object" ? <span className="font-mono text-2xs">{JSON.stringify(v)}</span> : String(v).length <= 48 ? <span className="whitespace-nowrap">{String(v)}</span> : String(v);
  }
}

export interface AttrCol {
  attr: string;
  header: string;
  type?: CellType;
  hidden?: boolean;
  width?: number;
  /** Custom renderer (gets the raw value and the row). */
  render?: (v: any, r: Rec) => ReactNode;
}

/** Record name column linking to the record detail page. */
export const nameCol = (header = "Name", width = 240): Column<Rec> => ({
  id: "name", header, sortKey: "name", pinned: true, width,
  cell: (r) => (
    <span className="flex items-center gap-1.5 min-w-0">
      <Link to={`/records/${r.id}`} className="font-medium hover:underline truncate" onClick={(e) => e.stopPropagation()}>{r.name || r.source_id}</Link>
      {r.missing_since && <Badge className="bg-unknown-soft text-unknown" title="No longer returned by the source">Missing</Badge>}
    </span>
  ),
});
export const instanceCol: Column<Rec> = { id: "instance", header: "Instance", cell: (r) => <span className="text-fg-muted whitespace-nowrap">{r.instance_name}</span>, width: 190 };
export const seenCol: Column<Rec> = { id: "last_seen_at", header: "Collected", sortKey: "last_seen_at", cell: (r) => <RelativeTime value={r.last_seen_at} />, width: 110 };

export function attrCols(cols: AttrCol[]): Column<Rec>[] {
  return cols.map((c) => ({
    id: c.attr, header: c.header, sortKey: `attr.${c.attr}`, defaultHidden: c.hidden, width: c.width,
    align: c.type === "num" || c.type === "pct" || c.type === "bytes" || c.type === "mb" ? ("right" as const) : undefined,
    cell: (r: Rec) => (c.render ? c.render(getPath(r.attributes, c.attr), r) : renderValue(getPath(r.attributes, c.attr), c.type)),
  }));
}

export interface TileSpec {
  label: string;
  /** tab id the tile deep-links to */
  tab: string;
  field: string;
  /** count of records whose attribute equals one of these (as text, case-insensitive) */
  values: string[];
  tone?: "default" | "ok" | "warn" | "crit" | "unknown" | "info";
  info?: string;
  /** key of the check that reports this condition: devices exempted from that check are left out of the count */
  exemptCheck?: string;
}

export interface AssuranceItem { instance_id: string; category: string; status: string; type_key: string; exceptions: { code: string; message: string }[] }

/**
 * What an empty list means, given the state of the collection behind it. An empty list only means
 * "nothing to report" when the data was collected: otherwise it says why there is nothing to show.
 * ``rel`` = the latest assurance results for the data the list is drawn from.
 */
export function collectionEmptyState(rel: AssuranceItem[], hasInstances: boolean): { variant: EmptyVariant; title?: string; body?: string; collected: boolean } {
  if (!hasInstances) {
    return { variant: "no-records", collected: false, title: "No integration configured",
      body: "No integration instance of this type has been added, so there is nothing to show. An administrator can add one under Administration → Integrations." };
  }
  if (rel.length && rel.every((a) => a.exceptions?.some((e) => e.code === "capability_unsupported"))) {
    return { variant: "unsupported", collected: false, body: rel[0].exceptions.find((e) => e.code === "capability_unsupported")?.message };
  }
  if (rel.some((a) => a.status === "failed")) return { variant: "collection-failed", collected: false };
  if (rel.length === 0 || rel.every((a) => a.status === "not_collected")) {
    return { variant: "no-records", collected: false, title: "Not yet collected",
      body: "No collection has completed for this data category yet. An empty list here does not mean there is nothing to report." };
  }
  return { variant: "no-records", collected: true };
}

export interface DomainTab {
  id: string;
  label: string;
  /** comma separated integration type keys */
  types: string;
  /** comma separated record kinds */
  kinds: string;
  /** collection category (for assurance / capability lookups) */
  category?: string;
  assetTypes?: string;
  columns: AttrCol[];
  nameHeader?: string;
  filters?: FilterDef[];
  quickFilters?: QuickFilter[];
  /** deep-link filter keys without a control: key -> chip label */
  passthrough?: Record<string, string>;
  defaultSort?: string;
  note?: ReactNode;
  extraBaseParams?: Record<string, string>;
}

export interface DomainConfig {
  id: string;
  title: string;
  description: string;
  /** integration types this page is about (instances strip, checks, issues, capabilities) */
  types: string[];
  tabs: DomainTab[];
  tiles?: TileSpec[];
  /** leave name-identified (VDI) devices out of the tile counts, as this platform's checks do */
  tilesExcludeVdi?: boolean;
  notice?: ReactNode;
  /** only show checks whose key matches */
  checkFilter?: (key: string, integrationType: string) => boolean;
  /** additional check keys from other integration types (e.g. coverage checks) */
  extraCheckKeys?: string[];
  /** only list capabilities whose key/label matches */
  capabilityFilter?: (key: string, label: string) => boolean;
  extraTabs?: { id: string; label: string; render: (ctx: { instanceId: string }) => ReactNode }[];
  /** like extraTabs, but placed first - the page opens on the first of these */
  leadTabs?: { id: string; label: string; render: (ctx: { instanceId: string }) => ReactNode }[];
}

export const sel = (key: string, label: string, values: (string | [string, string])[]): FilterDef => ({
  key, label, type: "select", options: values.map((v) => (Array.isArray(v) ? { value: v[0], label: v[1] } : { value: v, label: v })),
});
