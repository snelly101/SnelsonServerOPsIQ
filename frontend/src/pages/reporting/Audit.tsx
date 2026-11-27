import { useQuery } from "@tanstack/react-query";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { DataTable, type Column } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Sheet } from "@/components/ui/dialog";
import { KeyValue, PageHeader, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/utils";

interface AuditRow { id: number; at: string; actor_name: string; actor_type: string; action: string; object_type: string; object_id: string; before: any; after: any; request_id: string; ip: string; sha256: string; prev_sha256: string | null }

const fmt = (v: unknown) => (v === undefined ? "—" : typeof v === "string" ? v : JSON.stringify(v));

/** Field-level before/after comparison. Secrets are already redacted by the backend. */
export function DiffView({ before, after }: { before: Record<string, any> | null; after: Record<string, any> | null }) {
  if (!before && !after) return <p className="text-sm text-fg-muted">No values were recorded for this action.</p>;
  const keys = Array.from(new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})])).sort();
  const changed = keys.filter((k) => JSON.stringify(before?.[k]) !== JSON.stringify(after?.[k]));
  const same = keys.length - changed.length;
  return (
    <div>
      <table className="w-full text-xs">
        <thead><tr className="border-b text-left"><th className="label py-1 pr-2 font-medium">Field</th><th className="label py-1 pr-2 font-medium">Previous</th><th className="label py-1 font-medium">New</th></tr></thead>
        <tbody>
          {changed.map((k) => (
            <tr key={k} className="border-b align-top">
              <td className="py-1.5 pr-2 font-mono text-fg-muted">{k}</td>
              <td className="py-1.5 pr-2 font-mono break-all">{before && k in before ? <del className="no-underline bg-crit-soft text-crit rounded px-1">{fmt(before[k])}</del> : <span className="text-fg-subtle">not set</span>}</td>
              <td className="py-1.5 font-mono break-all">{after && k in after ? <ins className="no-underline bg-ok-soft text-ok rounded px-1">{fmt(after[k])}</ins> : <span className="text-fg-subtle">removed</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {changed.length === 0 && <p className="text-sm text-fg-muted py-1">No field differs between the recorded previous and new values.</p>}
      {same > 0 && <p className="mt-1.5 text-xs text-fg-subtle">{same} unchanged field{same === 1 ? "" : "s"} not shown.</p>}
    </div>
  );
}

const columns: Column<AuditRow>[] = [
  { id: "at", header: "Time", sortKey: "at", width: 170, pinned: true, cell: (r) => formatDateTime(r.at) },
  { id: "actor", header: "User / service", sortKey: "actor_name", width: 170, cell: (r) => <>{r.actor_name}{r.actor_type === "service" && <span className="ml-1.5 text-2xs text-fg-subtle">service</span>}</> },
  { id: "action", header: "Action", sortKey: "action", width: 240, cell: (r) => <code className="font-mono text-xs">{r.action}</code> },
  { id: "object", header: "Affected object", width: 300, cell: (r) => <span className="text-fg-muted">{r.object_type}{r.object_id && <> · <span className="font-mono text-xs">{r.object_id}</span></>}</span> },
  { id: "request", header: "Request ID", width: 170, defaultHidden: true, cell: (r) => <code className="font-mono text-xs">{r.request_id || "—"}</code> },
  { id: "ip", header: "Source IP", width: 130, defaultHidden: true, cell: (r) => r.ip || "—" },
];
const ACTIONS = ["auth", "integration", "check", "issue", "asset", "matching_rule", "maintenance_window", "exclusion", "daily_review", "report", "notification", "user", "role_mapping", "retention", "settings", "correlation", "credentials"];
const OBJECTS = ["issue", "integration_instance", "check_definition", "asset", "source_record", "asset_matching_rule", "maintenance_window", "exclusion", "daily_review", "daily_snapshot", "notification_rule", "notification_channel", "user", "system_setting", "retention_policy"];

export function Audit() {
  const [row, setRow] = useState<AuditRow | null>(null);
  const [verify, setVerify] = useState(false);
  const v = useQuery<{ ok: boolean; checked: number; broken_at_id: number | null }>({ queryKey: ["/audit/verify"], queryFn: () => api.get("/audit/verify"), enabled: verify, staleTime: 0, gcTime: 0 });
  return (
    <>
      <PageHeader title="Audit History" description="Append-only, hash-chained record of sign-ins and administrative actions. Records cannot be edited or deleted through the application."
        actions={<Button onClick={() => (verify ? v.refetch() : setVerify(true))} loading={v.isFetching}><ShieldCheck />Verify integrity</Button>} />
      {verify && (
        <div className="mb-3" aria-live="polite">
          {v.isFetching ? <Skeleton className="h-9" />
            : v.isError ? <p role="alert" className="rounded-md border border-crit/40 bg-crit-soft px-3.5 py-2 text-sm text-crit">Verification could not be completed: {(v.error as Error).message}</p>
            : v.data?.ok ? <p className="flex items-center gap-2 rounded-md border border-border bg-surface px-3.5 py-2 text-sm"><ShieldCheck className="size-4 text-ok" aria-hidden /><span><span className="font-medium text-ok">Hash chain intact.</span> {formatNumber(v.data.checked)} records were recomputed and every link matches.</span></p>
            : v.data ? <p role="alert" className="flex items-center gap-2 rounded-md border border-crit/40 bg-crit-soft px-3.5 py-2 text-sm"><ShieldAlert className="size-4 text-crit" aria-hidden /><span><span className="font-medium text-crit">Hash chain broken at record #{v.data.broken_at_id}.</span> {formatNumber(v.data.checked)} earlier records verified. This indicates a modified or removed record (the oldest records are removed by the retention policy after its retention period).</span></p>
            : null}
        </div>
      )}
      <DataTable<AuditRow> tableId="audit" endpoint="/audit" rowKey={(r) => r.id} columns={columns} defaultSort="-at" exportName={false} onRowClick={setRow}
        filters={[
          { key: "action", label: "Action area", type: "select", options: ACTIONS.map((a) => ({ value: a, label: a.replace(/_/g, " ") })) },
          { key: "object_type", label: "Object type", type: "select", options: OBJECTS.map((o) => ({ value: o, label: o.replace(/_/g, " ") })) },
          { key: "actor_name", label: "User", type: "text", placeholder: "Name contains…" },
          { key: "object_id", label: "Object ID", type: "text", placeholder: "Exact ID" },
        ]}
        quickFilters={[
          { id: "signin", label: "Sign-ins", filters: { action: "auth" } }, { id: "integrations", label: "Integrations & credentials", filters: { action: "integration" } },
          { id: "policy", label: "Check & policy changes", filters: { action: "check" } }, { id: "issues", label: "Issue actions", filters: { action: "issue" } },
          { id: "assets", label: "Asset correlation", filters: { action: "asset" } }, { id: "roles", label: "Role changes", filters: { action: "user" } },
        ]} />
      <Sheet open={!!row} onOpenChange={() => setRow(null)} title={row?.action ?? ""} subtitle={row && <>{row.actor_name} · {formatDateTime(row.at)}</>} width="max-w-2xl">
        {row && (
          <div className="space-y-4">
            <KeyValue items={[
              ["Record", `#${row.id}`], ["User / service", `${row.actor_name} (${row.actor_type})`], ["Timestamp", formatDateTime(row.at)], ["Action", <code className="font-mono text-xs">{row.action}</code>],
              ["Affected object", `${row.object_type} ${row.object_id}`], ["Request ID", <code className="font-mono text-xs">{row.request_id}</code>], ["Source IP", row.ip],
            ]} />
            <section><h3 className="label mb-1.5">Previous and new values</h3><DiffView before={row.before} after={row.after} /></section>
            <section><h3 className="label mb-1.5">Integrity</h3>
              <KeyValue items={[["Record hash", <code className="font-mono text-xs break-all">{row.sha256}</code>], ["Previous hash", row.prev_sha256 ? <code className="font-mono text-xs break-all">{row.prev_sha256}</code> : "first record"]]} />
            </section>
          </div>
        )}
      </Sheet>
    </>
  );
}
