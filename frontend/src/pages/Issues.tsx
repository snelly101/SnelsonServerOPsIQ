import { useQuery } from "@tanstack/react-query";
import { CheckCheck, ShieldOff, Tags, Ticket, UserPlus } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { IssueActionDialog, type IssueDialogKind } from "@/components/issues/IssueDialogs";
import { DataTable, type Column, type FilterDef, type QuickFilter } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Badge, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { CLASSIFICATION_LABELS, MaintenanceBadge, SeverityBadge, WORKFLOW_LABELS } from "@/components/ui/status";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames, useSummary } from "@/lib/queries";
import type { Issue, Paged } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";

export function TechnicalStateTag({ issue }: { issue: Pick<Issue, "technical_state"> }) {
  if (issue.technical_state === "resolved") return <Badge className="bg-ok-soft text-ok">Resolved</Badge>;
  if (issue.technical_state === "unknown") return <Badge className="bg-unknown-soft text-unknown" title="Source data unavailable: the fault cannot be confirmed as fixed">Unknown</Badge>;
  return <Badge tone="outline">Open</Badge>;
}

function TicketsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [multiple, setMultiple] = useState(true);
  const q = useQuery<Paged<any>>({ queryKey: ["/tickets", multiple], queryFn: () => api.get("/tickets", { multiple, page_size: 100 }), enabled: open });
  if (!open) return null;
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()} title="Helpdesk ticket references" size="lg" description="Tickets recorded in OpsIQ and the issues linked to each.">
      <label className="mb-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={multiple} onChange={(e) => setMultiple(e.target.checked)} /> Only tickets associated with multiple issues</label>
      {q.isLoading || (!q.data && !q.isError) ? <Skeleton className="h-32" /> : q.isError ? <ErrorState error={q.error} retry={() => q.refetch()} />
        : q.data!.items.length === 0 ? <EmptyState variant={multiple ? "no-match" : "no-records"} title={multiple ? "No ticket is linked to more than one issue" : "No ticket references recorded"} >{multiple ? "Untick the filter to see every recorded ticket." : "Record a ticket against an issue to see it here."}</EmptyState>
        : (
          <table className="w-full text-sm">
            <thead><tr className="border-b text-left text-xs text-fg-muted [&>th]:py-1.5 [&>th]:font-medium"><th>Ticket</th><th>Logged by</th><th>Recorded</th><th className="text-right">Issues</th></tr></thead>
            <tbody>{q.data!.items.map((t) => (
              <tr key={t.id} className="border-b last:border-0 [&>td]:py-1.5">
                <td>{t.url ? <a href={t.url} target="_blank" rel="noreferrer noopener" className="text-accent hover:underline">{t.number}</a> : t.number}</td>
                <td>{t.logged_by_name}</td><td className="text-xs">{formatDateTime(t.logged_at)}</td>
                <td className="text-right"><Link to={`/issues?state=open,unknown,resolved&ticket=${encodeURIComponent(t.number)}`} onClick={onClose} className="text-accent hover:underline tabular">{t.issue_count}</Link></td>
              </tr>
            ))}</tbody>
          </table>
        )}
    </Dialog>
  );
}

export function Issues() {
  const { can } = useAuth();
  const navigate = useNavigate();
  const names = useIntegrationNames();
  const summary = useSummary();
  const [sp] = useSearchParams();
  const [dialog, setDialog] = useState<{ kind: IssueDialogKind; ids: string[]; clear: () => void } | null>(null);
  const [ticketsOpen, setTicketsOpen] = useState(false);
  const i = summary.data?.issues;

  const quick = useMemo((): QuickFilter[] => [
    { id: "attention", label: "Not acknowledged", filters: { state: "active", acknowledged: "false" } },
    { id: "acked", label: "Acknowledged", filters: { state: "active", acknowledged: "true" } },
    { id: "active", label: "All active", filters: { state: "active" }, count: i ? i.open + i.unknown_state : null },
    { id: "crit-unack", label: "Critical, not acknowledged", filters: { state: "active", classification: "critical_unacknowledged" }, count: i?.critical_unacknowledged },
    { id: "new", label: "New today", filters: { state: "active", classification: "new" }, count: i?.new_today },
    { id: "recurring", label: "Recurring", filters: { state: "active", classification: "recurring" }, count: i?.recurring },
    { id: "no-ticket", label: "Without ticket", filters: { state: "active", has_ticket: "false" }, count: i?.without_ticket },
    { id: "ticket", label: "With ticket", filters: { state: "active", has_ticket: "true" }, count: i?.with_ticket },
    { id: "awaiting", label: "Awaiting investigation", filters: { state: "active", classification: "awaiting_investigation" } },
    { id: "long", label: "Open 7+ days", filters: { state: "active", older_than_days: "7" } },
    { id: "risk", label: "Accepted risk", filters: { state: "active", workflow: "accepted_risk" }, count: i?.accepted_risk },
    { id: "mine", label: "Assigned to me", filters: { state: "active", assignee: "me" } },
    { id: "unknown", label: "Unknown (no source data)", filters: { state: "unknown" }, count: i?.unknown_state },
    { id: "resolved-today", label: "Resolved today", filters: { state: "resolved", classification: "resolved_today" }, count: i?.resolved_today },
    { id: "resolved", label: "All resolved", filters: { state: "resolved" } },
  ], [i]);

  const filters: FilterDef[] = useMemo(() => [
    { key: "severity", label: "Severity", type: "select", options: [{ value: "critical", label: "Critical" }, { value: "warning", label: "Warning" }, { value: "info", label: "Info" }] },
    { key: "workflow", label: "Workflow", type: "select", options: Object.entries(WORKFLOW_LABELS).map(([value, label]) => ({ value, label })) },
    { key: "integration_type", label: "Integration", type: "select", options: Object.entries(names).map(([value, label]) => ({ value, label })) },
    { key: "origin", label: "Source", type: "select", options: [{ value: "opsiq", label: "Calculated by OpsIQ" }, { value: "native", label: "Vendor-native alert" }] },
    { key: "ticket", label: "Ticket number", type: "text", placeholder: "Ticket number" },
  ], [names]);

  const columns: Column<Issue>[] = useMemo(() => [
    { id: "severity", header: "Severity", sortKey: "severity", width: 104, cell: (r) => <SeverityBadge severity={r.severity} /> },
    { id: "ref", header: "ID", sortKey: "ref", width: 92, cell: (r) => <span className="tabular text-xs text-fg-muted whitespace-nowrap">{r.ref}</span> },
    { id: "title", header: "Issue", sortKey: "title", pinned: true, minWidth: 320, cell: (r) => (
      <div className="min-w-0">
        <Link to={`/issues/${r.id}`} className="font-medium hover:underline">{r.title}</Link>
        {r.in_maintenance && <span className="ml-2"><MaintenanceBadge /></span>}
        {r.origin === "native" && <Badge tone="outline" className="ml-2">Vendor alert</Badge>}
      </div>
    ) },
    { id: "asset", header: "Asset", width: 170, cell: (r) => r.asset_id
      ? <Link to={`/assets/${r.asset_id}`} onClick={(e) => e.stopPropagation()} className="text-accent hover:underline" title="Open the unified asset">{r.asset_name || "Open asset"}</Link>
      : <span className="text-fg-subtle" title="This issue is not about a device in the unified inventory">—</span> },
    { id: "technical", header: "Technical state", sortKey: "technical_state", width: 120, cell: (r) => <TechnicalStateTag issue={r} /> },
    { id: "classification", header: "Classification", width: 150, cell: (r) => <span className="text-xs">{CLASSIFICATION_LABELS[r.classification] ?? r.classification}{r.recurrence_count > 0 && r.classification !== "recurring" ? <span className="text-fg-subtle"> · recurred ×{r.recurrence_count}</span> : null}</span> },
    { id: "workflow", header: "Workflow", sortKey: "workflow_state", width: 140, defaultHidden: true, cell: (r) => <span className="text-xs">{WORKFLOW_LABELS[r.workflow_state] ?? r.workflow_state}</span> },
    { id: "integration", header: "Integration", sortKey: "integration_type", width: 170, cell: (r) => <div className="text-xs"><div>{names[r.integration_type] ?? r.integration_type}</div><div className="text-fg-subtle truncate">{r.instance_name ?? "—"}</div></div> },
    { id: "first", header: "First detected", sortKey: "first_detected_at", width: 120, cell: (r) => <RelativeTime className="text-xs" value={r.first_detected_at} /> },
    { id: "last", header: "Last detected", sortKey: "last_detected_at", width: 120, cell: (r) => <RelativeTime className="text-xs" value={r.last_detected_at} /> },
    { id: "ninja", header: "Last NinjaOne check-in", sortKey: "ninjaone_last_contact_at", width: 160,
      cell: (r) => r.ninjaone_last_contact_at ? <RelativeTime className="text-xs" value={r.ninjaone_last_contact_at} />
        : <span className="text-xs text-fg-subtle" title={r.asset_id ? "This device has no NinjaOne record" : "This issue is not about a device"}>{r.asset_id ? "Not in NinjaOne" : "—"}</span> },
    { id: "age", header: "Open for", sortKey: "opened_at", width: 90, align: "right", defaultHidden: true, cell: (r) => `${r.age_days} d` },
    { id: "detections", header: "Detections", sortKey: "detection_count", width: 96, align: "right", defaultHidden: true, cell: (r) => r.detection_count },
    { id: "assignee", header: "Assigned to", width: 130, cell: (r) => r.assigned_to_name ? <span className="text-xs">{r.assigned_to_name}</span> : <span className="text-xs text-fg-subtle">Unassigned</span> },
    { id: "tickets", header: "Helpdesk ticket", width: 140, cell: (r) => r.tickets.length ? (
      <span className="text-xs">{r.tickets.map((t, idx) => <span key={t.id}>{idx > 0 && ", "}{t.url ? <a href={t.url} target="_blank" rel="noreferrer noopener" className="text-accent hover:underline">{t.number}</a> : t.number}</span>)}</span>
    ) : r.technical_state === "resolved" ? <span className="text-xs text-fg-subtle">—</span> : <span className="text-xs text-warn">No ticket</span> },
    { id: "resolved", header: "Resolved", sortKey: "resolved_at", width: 120, defaultHidden: true, cell: (r) => <RelativeTime className="text-xs" value={r.resolved_at} empty="—" /> },
  ], [names]);

  const canWrite = can("issues.write");
  return (
    <>
      <PageHeader title="Issues & Alerts"
        description="One issue per fault, however many times it is detected. This view opens on issues nobody has acknowledged yet; acknowledged issues stay open and keep their severity, and are under “Acknowledged” and “All active”."
        actions={<Button size="sm" onClick={() => setTicketsOpen(true)}><Tags /> Ticket references</Button>} />
      <DataTable<Issue>
        tableId="issues" endpoint="/issues" columns={columns} rowKey={(r) => r.id} quickFilters={quick} filters={filters}
        defaultFilters={{ state: "active", acknowledged: "false" }} passthrough={{ check_id: "Filtered by check", instance_id: "Filtered by instance", asset_id: "Filtered by asset" }}
        searchable="Search issues" exportName="opsiq-issues" selectable={canWrite} refetchInterval={60_000}
        onRowClick={(r) => navigate(`/issues/${r.id}`)}
        emptyTitle={sp.get("state") === "resolved" ? "No resolved issues" : "No active issues"}
        emptyBody="No issues are recorded for this view. Confirm on Daily Assurance that data collection is complete before treating this as healthy."
        bulkActions={(rows, clear) => {
          const ids = rows.map((r) => r.id);
          return (
            <>
              <Button size="sm" onClick={() => setDialog({ kind: "acknowledge", ids, clear })}><CheckCheck /> Acknowledge</Button>
              <Button size="sm" onClick={() => setDialog({ kind: "assign", ids, clear })}><UserPlus /> Assign</Button>
              <Button size="sm" onClick={() => setDialog({ kind: "ticket", ids, clear })}><Ticket /> Link helpdesk ticket</Button>
              {can("policies.write") && <Button size="sm" onClick={() => setDialog({ kind: "exclude", ids, clear })}><ShieldOff /> Exclude from this check…</Button>}
            </>
          );
        }} />
      <IssueActionDialog kind={dialog?.kind ?? null} ids={dialog?.ids ?? []} onClose={() => setDialog(null)} onDone={() => dialog?.clear()} />
      <TicketsDialog open={ticketsOpen} onClose={() => setTicketsOpen(false)} />
    </>
  );
}
