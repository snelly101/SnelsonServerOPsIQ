import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { ErrorState } from "@/components/ui/empty-state";
import { Card, CardHeader, KeyValue, PageHeader, Skeleton } from "@/components/ui/misc";
import { AssuranceBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/utils";
import { formatMs, RunStatus, SimpleTable, YesNo } from "./shared";

export function RunDetail() {
  const { id } = useParams();
  const q = useQuery<any>({ queryKey: ["/runs", id], queryFn: () => api.get(`/runs/${id}`), refetchInterval: (query) => (query.state.data?.status === "running" ? 3000 : false) });
  if (q.isLoading) return <div className="space-y-3"><Skeleton className="h-10 w-72" /><Skeleton className="h-64" /></div>;
  if (q.isError) return <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>;
  const r = q.data;
  const n = (v: number | null | undefined) => (v === null || v === undefined ? null : formatNumber(v));
  const statuses = Object.entries(r.http_statuses ?? {}).map(([k, v]) => `${k} × ${v}`).join(", ");
  return (
    <>
      <PageHeader title={`Collection run — ${r.instance_name} / ${r.category}`}
        description={<>Started {formatDateTime(r.started_at)} · <Link className="text-accent hover:underline" to={`/admin/integrations/${r.instance_id}`}>{r.instance_name}</Link> · <Link className="text-accent hover:underline" to="/admin/integrations?tab=log">Collection log</Link></>}
        actions={<RunStatus status={r.status} />} />
      {r.error_message && <p role="alert" className="mb-3 rounded-md border border-crit/40 bg-crit-soft px-3.5 py-2 text-sm"><span className="font-semibold text-crit font-mono">{r.error_class}</span> at stage “{r.stage}”: {r.error_message}</p>}
      {(r.warnings ?? []).length > 0 && (
        <div className="mb-3 rounded-md border border-warn/40 bg-warn-soft px-3.5 py-2 text-sm"><p className="font-semibold text-warn">Warnings</p><ul className="list-disc pl-5">{r.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul></div>
      )}
      <div className="grid gap-3 lg:grid-cols-3">
        <Card><CardHeader title="Execution" /><div className="p-3.5"><KeyValue items={[
          ["Result", <RunStatus status={r.status} />], ["Final stage", r.stage], ["Trigger", r.trigger], ["Scope", r.is_full ? "Full collection" : "Incremental"],
          ["Started", formatDateTime(r.started_at)], ["Finished", formatDateTime(r.finished_at)], ["Duration", formatMs(r.duration_ms)], ["Worker", r.worker], ["Run ID", <code className="font-mono text-xs break-all">{r.id}</code>],
        ]} /></div></Card>
        <Card><CardHeader title="Connection and API" /><div className="p-3.5"><KeyValue items={[
          ["Connection", <YesNo value={r.connection_ok} yes="Succeeded" no="Failed" unknown="Not reached" />], ["Authentication", <YesNo value={r.auth_ok} yes="Succeeded" no="Failed" unknown="Not reached" />],
          ["API permissions", <YesNo value={r.permissions_ok} yes="Sufficient" no="Denied" unknown="Not determined" />], ["API requests", n(r.request_count)], ["Retries", n(r.retry_count)],
          ["HTTP responses", statuses || null], ["Pagination complete", <YesNo value={r.pagination_complete} yes="Yes" no="No — stopped early" unknown="Not determined" />],
        ]} /></div></Card>
        <Card><CardHeader title="Record reconciliation" description="Every stage must reconcile; nothing is silently discarded." /><div className="p-3.5"><KeyValue items={[
          ["Source-reported total", r.source_reported_count == null ? <span className="text-fg-subtle">not provided by this API</span> : n(r.source_reported_count)],
          ["Configured expectation", n(r.expected_count)], ["Previous count", n(r.previous_count)], ["Received", n(r.received_count)], ["Unique", n(r.unique_count)],
          ["Duplicates", n(r.duplicate_count)], ["Rejected (validation)", n(r.rejected_count)], ["Skipped (deliberate)", n(r.skipped_count)], ["Processed", n(r.processed_count)],
          ["Persisted (re-counted)", r.persisted_count == null ? <span className="text-fg-subtle">not persisted</span> : n(r.persisted_count)],
          ["New / changed / gone missing", `${r.new_count} / ${r.changed_count} / ${r.missing_count}`],
        ]} /></div></Card>
      </div>
      {r.assurance && (
        <Card className="mt-3">
          <CardHeader title="Assurance verdict for this run" actions={<AssuranceBadge status={r.assurance.status} />} description={<Link className="text-accent hover:underline" to="/daily-assurance">Open Daily Assurance</Link>} />
          {(r.assurance.exceptions ?? []).length > 0 ? <ul className="p-3.5 list-disc pl-8 text-sm">{r.assurance.exceptions.map((e: any, i: number) => <li key={i}><span className="font-mono text-xs text-fg-muted">{e.code}</span> — {e.message}</li>)}</ul>
            : <p className="p-3.5 text-sm text-fg-muted">No exceptions were recorded.</p>}
        </Card>
      )}
      <Card className="mt-3">
        <CardHeader title={`Errors, rejected and skipped records (${(r.errors ?? []).length})`} description="Up to 500 items are itemised per run; totals above are always complete." />
        <SimpleTable<any> rows={r.errors ?? []} rowKey={(e) => e.id} empty="No errors and no rejected or skipped records in this run."
          cols={[
            { header: "Stage", cell: (e) => e.stage }, { header: "Class", cell: (e) => <code className="font-mono text-xs">{e.error_class}</code> },
            { header: "Record", cell: (e) => e.record_ref ? <code className="font-mono text-xs break-all">{e.record_ref}</code> : <span className="text-fg-subtle">—</span> },
            { header: "Message", cell: (e) => <span className="text-xs">{e.message}</span> },
          ]} />
      </Card>
    </>
  );
}
