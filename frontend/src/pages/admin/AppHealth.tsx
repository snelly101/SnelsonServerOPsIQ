import { useQuery } from "@tanstack/react-query";
import { RotateCw } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/empty-state";
import { Card, KeyValue, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/utils";
import { formatBytes, formatMs, OpStatus, RunStatus, SimpleTable } from "./shared";

function Comp({ title, status, children }: { title: string; status?: string; children: ReactNode }) {
  return (
    <Card>
      <div className="flex items-center justify-between gap-2 border-b px-3.5 py-2"><h2 className="text-sm font-semibold">{title}</h2>{status && <OpStatus status={status} />}</div>
      <div className="p-3.5 text-sm">{children}</div>
    </Card>
  );
}

export function AppHealth() {
  const q = useQuery<any>({ queryKey: ["/app-health"], queryFn: () => api.get("/app-health"), refetchInterval: 30_000 });
  const c = q.data?.components ?? {};
  const pct = (free: number, total: number) => (total ? `${Math.round((free / total) * 100)}% free` : "");
  return (
    <>
      <PageHeader title="Application Health" description="S.A.M.'s own services. This page cannot report S.A.M.'s complete failure — monitor /healthz and /readyz from an external system as well (see docs/operations.md)."
        actions={<><span className="text-xs text-fg-muted" aria-live="polite">{q.data ? <>Checked <RelativeTime value={q.data.checked_at} /> · refreshes every 30 s</> : null}</span><Button onClick={() => q.refetch()} loading={q.isFetching}><RotateCw />Refresh</Button></>} />
      {q.isLoading ? <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{Array.from({ length: 9 }).map((_, i) => <Skeleton key={i} className="h-32" />)}</div>
        : q.isError ? <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>
        : (<>
          <div className={`mb-3 flex items-center gap-3 rounded-md border px-3.5 py-2.5 ${q.data.status === "error" ? "border-crit/40 bg-crit-soft" : q.data.status === "warning" ? "border-warn/40 bg-warn-soft" : "border-border bg-surface"}`} role="status">
            <OpStatus status={q.data.status} label={{ ok: "All components operating", warning: "Attention needed", error: "A component has failed", unknown: "Some components could not be assessed" }[q.data.status as string] ?? q.data.status} />
            <span className="text-xs text-fg-muted">Application version {q.data.version}</span>
          </div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            <Comp title="Backend API" status={c.api?.status}><p className="text-fg-muted">Responding to this request.</p></Comp>
            <Comp title="Database" status={c.database?.status}>
              {c.database?.status === "ok" ? <KeyValue items={[["Size", formatBytes(c.database.size_bytes)], ["Connections", c.database.connections], ["Est. growth / day", formatBytes(c.growth?.estimated_growth_bytes_per_day)]]} /> : <p className="text-crit">Not reachable: {c.database?.error}</p>}
            </Comp>
            <Comp title="Redis (cache and task broker)" status={c.redis?.status}>
              {c.redis?.status === "ok" ? <KeyValue items={[["Memory used", formatBytes(c.redis.used_memory_bytes)]]} /> : <p className="text-crit">Not reachable: {c.redis?.error}. Scheduler, worker and queue state cannot be determined.</p>}
            </Comp>
            <Comp title="Collection scheduler" status={c.scheduler?.status ?? "unknown"}>
              <p className={c.scheduler?.status === "ok" ? "text-fg-muted" : "text-crit"}>{c.scheduler?.detail ?? "State unknown (Redis unavailable)."}</p>
              {c.scheduler?.status === "error" && <p className="mt-1 text-xs text-fg-muted">No collections are being dispatched and no reports generated. Data will become stale.</p>}
            </Comp>
            <Comp title="Background workers" status={c.workers?.status ?? "unknown"}>
              {!c.workers ? <p className="text-fg-muted">State unknown (Redis unavailable).</p> : (() => {
                const collectors: string[] = c.workers.collection_workers ?? c.workers.active ?? [];
                const all: string[] = c.workers.all_workers ?? collectors;
                return (<>
                  {collectors.length ? <p className="text-fg-muted mb-1">{collectors.length} collection worker(s) responding:</p>
                    : <p className="text-crit">No collection worker is responding{c.workers.detail ? ` (${c.workers.detail})` : ""}. Queued collections and connection tests will not run.</p>}
                  <ul className="font-mono text-xs space-y-0.5">{all.map((w) => <li key={w}>{w}{!collectors.includes(w) && <span className="font-sans text-fg-subtle"> — system queue only</span>}</li>)}</ul>
                </>);
              })()}
            </Comp>
            <Comp title="Queue depth" status={c.queues?.status ?? "unknown"}>
              {c.queues ? <KeyValue items={Object.entries(c.queues.depth).map(([k, v]) => [k === "collect" ? "Collection queue" : "System queue", `${formatNumber(Number(v))} waiting`] as [ReactNode, ReactNode])} /> : <p className="text-fg-muted">State unknown (Redis unavailable).</p>}
            </Comp>
            <Comp title="Collections, last 24 h" status={c.collections_24h?.status}>
              {Object.keys(c.collections_24h?.by_status ?? {}).length === 0 ? <p className="text-fg-muted">No collection has run in the last 24 hours.</p> : (
                <SimpleTable<[string, any]> rows={Object.entries(c.collections_24h.by_status)} rowKey={(r) => r[0]}
                  cols={[{ header: "Result", cell: (r) => <RunStatus status={r[0]} /> }, { header: "Runs", align: "right", cell: (r) => formatNumber(r[1].count) }, { header: "Avg duration", align: "right", cell: (r) => formatMs(r[1].avg_ms) }, { header: "Longest", align: "right", cell: (r) => formatMs(r[1].max_ms) }]} />
              )}
            </Comp>
            <Comp title="Notification delivery, last 24 h" status={c.notifications_24h?.status}>
              {Object.keys(c.notifications_24h?.by_status ?? {}).length === 0 ? <p className="text-fg-muted">No notifications were generated.</p>
                : <KeyValue items={Object.entries(c.notifications_24h.by_status).map(([k, v]) => [k.replace(/_/g, " "), formatNumber(Number(v))] as [ReactNode, ReactNode])} />}
            </Comp>
            <Comp title="Host resources (API container)" status={c.host?.status}>
              <KeyValue items={[["Disk", `${formatBytes(c.host?.disk_free_bytes)} of ${formatBytes(c.host?.disk_total_bytes)} · ${pct(c.host?.disk_free_bytes, c.host?.disk_total_bytes)}`], ["CPU utilisation", c.host?.cpu_pct != null ? `${c.host.cpu_pct}%` : null], ["Memory utilisation", c.host?.memory_pct != null ? `${c.host.memory_pct}%` : null]]} />
              <p className="mt-1.5 text-xs text-fg-subtle">{c.host?.note}</p>
            </Comp>
            <Comp title="TLS certificate" status={c.certificate?.status}>
              {c.certificate?.expires_at ? <KeyValue items={[["Expires", formatDateTime(c.certificate.expires_at)], ["Days remaining", c.certificate.days_remaining]]} /> : <p className="text-fg-muted">{c.certificate?.detail}</p>}
            </Comp>
            <Comp title="Application backup" status={c.backup?.status}>
              {c.backup?.last_success_at ? <KeyValue items={[["Last successful backup", <RelativeTime value={c.backup.last_success_at} />]]} /> : <p className="text-fg-muted">{c.backup?.detail}</p>}
            </Comp>
            <Comp title="Failed background jobs, last 24 h" status={c.failed_jobs_24h?.status}>
              <p className={c.failed_jobs_24h?.count ? "text-warn font-medium" : "text-fg-muted"}>{formatNumber(c.failed_jobs_24h?.count ?? 0)} failed job(s)</p>
            </Comp>
          </div>
          {(c.failed_jobs_24h?.recent ?? []).length > 0 && (
            <Card className="mt-3">
              <div className="border-b px-3.5 py-2"><h2 className="text-sm font-semibold">Most recent job failures</h2></div>
              <SimpleTable<any> rows={c.failed_jobs_24h.recent} rowKey={(j) => j.id}
                cols={[{ header: "When", cell: (j) => formatDateTime(j.at) }, { header: "Task", cell: (j) => <code className="font-mono text-xs">{j.task}</code> }, { header: "Error", cell: (j) => <span className="text-xs text-crit break-all">{j.error}</span> }]} />
            </Card>
          )}
        </>)}
    </>
  );
}
