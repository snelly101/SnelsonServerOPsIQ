import { Link, useNavigate } from "react-router-dom";
import { DataTable, type Column } from "@/components/table/DataTable";
import { Badge, PageHeader } from "@/components/ui/misc";
import { useIntegrationNames } from "@/lib/queries";
import { formatDateTime, titleCase } from "@/lib/utils";
import { DiffView } from "../domain/RecordDetail";

interface Change { id: number; changed_at: string; change_type: string; diff: Record<string, any>; source_record_id: number; run_id: string | null; name: string; integration_type: string; kind: string; asset_id: string | null; instance_name: string }
const LABEL: Record<string, { label: string; cls: string }> = {
  created: { label: "Newly discovered", cls: "bg-info-soft text-info" }, missing: { label: "Disappeared from source", cls: "bg-warn-soft text-warn" },
  returned: { label: "Returned", cls: "bg-ok-soft text-ok" }, updated: { label: "Attributes changed", cls: "bg-muted text-fg-muted" },
};

export function InventoryChanges() {
  const names = useIntegrationNames();
  const navigate = useNavigate();
  const columns: Column<Change>[] = [
    { id: "at", header: "When", sortKey: "changed_at", width: 150, cell: (r) => <span className="text-xs whitespace-nowrap">{formatDateTime(r.changed_at)}</span> },
    { id: "type", header: "Change", width: 180, cell: (r) => <Badge className={LABEL[r.change_type]?.cls}>{LABEL[r.change_type]?.label ?? r.change_type}</Badge> },
    { id: "name", header: "Record", sortKey: "name", pinned: true, minWidth: 220, cell: (r) => <Link className="font-medium hover:underline" to={`/records/${r.source_record_id}`} onClick={(e) => e.stopPropagation()}>{r.name}</Link> },
    { id: "kind", header: "Kind", width: 140, cell: (r) => titleCase(r.kind) },
    { id: "source", header: "Source", width: 220, cell: (r) => <div className="text-xs"><div>{names[r.integration_type] ?? r.integration_type}</div><div className="text-fg-subtle">{r.instance_name}</div></div> },
    { id: "asset", header: "Asset", width: 90, cell: (r) => (r.asset_id ? <Link className="text-accent hover:underline text-xs" to={`/assets/${r.asset_id}`} onClick={(e) => e.stopPropagation()}>Open</Link> : <span className="text-fg-subtle">—</span>) },
    { id: "fields", header: "Changed fields", width: 260, cell: (r) => <span className="text-xs text-fg-muted">{Object.keys(r.diff ?? {}).map((k) => k.replace(/^_/, "")).join(", ")}</span> },
  ];
  return (
    <>
      <PageHeader title="Inventory Changes"
        description="Devices that appeared, disappeared from a source, returned or changed. A record that disappears is flagged as missing - it is never deleted automatically, and its issues are not resolved." />
      <DataTable<Change> tableId="inventory-changes" endpoint="/inventory/changes" columns={columns} rowKey={(r) => r.id}
        filters={[
          { key: "integration_type", label: "Integration", type: "select", options: Object.entries(names).map(([value, label]) => ({ value, label })) },
          { key: "days", label: "Period", type: "select", options: [{ value: "1", label: "Last 24 hours" }, { value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }] },
          { key: "inventory_only", label: "Scope", type: "select", options: [{ value: "true", label: "Devices only" }, { value: "false", label: "All record kinds" }] },
        ]}
        quickFilters={[
          { id: "all", label: "New, missing, returned", filters: { change_type: "created,missing,returned" } }, { id: "new", label: "Newly discovered", filters: { change_type: "created" } },
          { id: "missing", label: "Disappeared", filters: { change_type: "missing" } }, { id: "returned", label: "Returned", filters: { change_type: "returned" } },
          { id: "updated", label: "Attribute changes", filters: { change_type: "updated" } },
        ]}
        defaultFilters={{ change_type: "created,missing,returned", days: "7" }} defaultSort="-changed_at" exportName={false}
        renderExpanded={(r) => (Object.keys(r.diff ?? {}).length ? <div className="max-w-3xl"><DiffView diff={r.diff} /></div> : <p className="text-xs text-fg-muted">No field-level detail for this change.</p>)}
        onRowClick={(r) => navigate(`/records/${r.source_record_id}`)}
        emptyTitle="No inventory changes in this period" emptyBody="No devices were added, removed or changed in the selected period." />
    </>
  );
}
