import { useQuery } from "@tanstack/react-query";
import { CircleCheck, Search, TriangleAlert } from "lucide-react";
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Sheet } from "@/components/ui/dialog";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Input, Select } from "@/components/ui/input";
import { Badge, Card, CardHeader, JsonView, KeyValue, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { ASSURANCE, AssuranceBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames } from "@/lib/queries";
import { cn, formatDateTime, formatMinutes, formatNumber, titleCase } from "@/lib/utils";

interface Row {
  id: number; run_id: string | null; instance_id: string; instance_name: string; type_key: string; instance_enabled: boolean; category: string; evaluated_at: string;
  status: string; status_label: string; expected_count: number | null; expected_basis: string; received_count: number | null; unique_count: number | null;
  processed_count: number | null; persisted_count: number | null; evaluated_count: number | null; excluded_count: number | null; previous_count: number | null;
  pct_change: number | null; baseline_7d: number | null; baseline_30d: number | null; last_success_at: string | null; freshness_minutes: number | null;
  exceptions: { code: string; message: string }[]; evidence: Record<string, any>;
}
interface ListResponse {
  overall: string; overall_label: string; counts: Record<string, number>; completeness: { usable: number; total: number; pct: number | null; method: string };
  items: Row[]; inventory_changes_24h: Record<string, number>; active_exclusions: number; statement: string;
}

const BASIS: Record<string, { label: string; tip: string }> = {
  source: { label: "source total", tip: "Independent authoritative total reported by the source API" },
  configured: { label: "configured", tip: "Manually configured expectation - not a verified source total" },
  historical: { label: "previous run", tip: "Previous collection count - a historical expectation, not a verified source total" },
  none: { label: "none", tip: "No expectation is available" },
};
const n = (v: number | null | undefined) => (v === null || v === undefined ? <span className="text-fg-subtle">—</span> : formatNumber(v));

function Detail({ id, onClose }: { id: number; onClose: () => void }) {
  const { can } = useAuth();
  const q = useQuery<any>({ queryKey: ["/assurance", id], queryFn: () => api.get(`/assurance/${id}`) });
  const d = q.data;
  return (
    <Sheet open onOpenChange={(o) => !o && onClose()} width="max-w-2xl"
      title={d ? `${d.instance_name} · ${titleCase(d.category)}` : "Assurance evidence"} subtitle={d ? `Evaluated ${formatDateTime(d.evaluated_at)}` : undefined}>
      {q.isLoading ? <div className="space-y-3"><Skeleton className="h-8" /><Skeleton className="h-44" /><Skeleton className="h-32" /></div>
        : q.isError ? <ErrorState error={q.error} retry={() => q.refetch()} />
        : (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center gap-2">
              <AssuranceBadge status={d.status} />
              {!d.instance_enabled && <Badge tone="outline">Integration disabled</Badge>}
            </div>

            <section>
              <h3 className="label mb-1.5">Reconciliation</h3>
              <table className="w-full text-sm rounded border border-border overflow-hidden">
                <tbody>
                  {d.stages.map((s: any, i: number) => {
                    const prev = i > 0 ? d.stages[i - 1].count : null;
                    const mismatch = (i === 3 || i === 4) && s.count != null && prev != null && s.count !== prev;
                    return (
                      <tr key={s.stage} className="border-b last:border-0">
                        <th scope="row" className="px-2.5 py-1.5 text-left font-normal text-fg-muted">{s.stage}{s.note && <div className="text-2xs text-fg-subtle">{s.note}</div>}</th>
                        <td className={cn("px-2.5 py-1.5 text-right tabular font-medium w-28", mismatch && "text-crit")}>{n(s.count)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              <p className="mt-1.5 text-xs text-fg-muted">
                Expected {n(d.expected_count)} ({BASIS[d.expected_basis]?.tip ?? d.expected_basis}). Previous collection {n(d.previous_count)}
                {d.pct_change !== null && d.pct_change !== undefined && <> ({d.pct_change > 0 ? "+" : ""}{d.pct_change}%)</>}
                {d.baseline_7d !== null && <> · 7-day baseline {Math.round(d.baseline_7d)}</>}{d.baseline_30d !== null && <> · 30-day baseline {Math.round(d.baseline_30d)}</>}.
              </p>
            </section>

            <section>
              <h3 className="label mb-1.5">Exceptions ({d.exceptions.length})</h3>
              {d.exceptions.length === 0 ? <p className="flex items-center gap-1.5 text-sm text-fg-muted"><CircleCheck className="size-4 text-ok" aria-hidden /> No exceptions recorded for this collection.</p> : (
                <ul className="space-y-1.5">
                  {d.exceptions.map((e: any, i: number) => (
                    <li key={i} className="flex gap-2 rounded border border-warn/30 bg-warn-soft px-2.5 py-1.5 text-sm">
                      <TriangleAlert className="size-4 text-warn shrink-0 mt-0.5" aria-hidden />
                      <div className="min-w-0"><div className="break-words">{e.message}</div><div className="text-2xs font-mono text-fg-muted">{e.code}</div></div>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {d.run && (
              <section>
                <h3 className="label mb-1.5">Collection run</h3>
                <KeyValue items={[
                  ["Run status", titleCase(d.run.status)], ["Trigger", d.run.trigger], ["Collection type", d.run.is_full ? "Full" : "Incremental"],
                  ["Started", formatDateTime(d.run.started_at)], ["Finished", formatDateTime(d.run.finished_at)], ["Duration", d.run.duration_ms !== null ? `${(d.run.duration_ms / 1000).toFixed(1)} s` : null],
                  ["Connection", yn(d.run.connection_ok)], ["Authentication", yn(d.run.auth_ok)], ["API permissions", yn(d.run.permissions_ok)],
                  ["API requests", `${d.run.request_count} (${d.run.retry_count} retries)`],
                  ["HTTP responses", Object.entries(d.run.http_statuses ?? {}).map(([k, v]) => `${k}×${v}`).join(", ") || null],
                  ["Pagination complete", yn(d.run.pagination_complete)],
                  ["New / changed / missing", `${d.run.new_count} / ${d.run.changed_count} / ${d.run.missing_count}`],
                  ["Rejected / skipped / duplicate", `${d.run.rejected_count} / ${d.run.skipped_count} / ${d.run.duplicate_count}`],
                  ["Run ID", <span className="font-mono text-xs break-all">{d.run.id}</span>],
                ]} />
                {d.run.error_message && <p role="alert" className="mt-2 rounded border border-crit/30 bg-crit-soft px-2.5 py-1.5 text-sm text-crit break-words"><span className="font-mono text-xs">{d.run.error_class}</span>: {d.run.error_message}</p>}
                {(d.run.warnings ?? []).length > 0 && <ul className="mt-2 list-disc pl-5 text-xs text-fg-muted space-y-0.5">{d.run.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>}
              </section>
            )}

            {d.errors.length > 0 && (
              <section>
                <h3 className="label mb-1.5">Rejected, skipped and failed records ({d.errors.length}{d.errors.length >= 300 ? "+" : ""})</h3>
                <div className="rounded border border-border max-h-64 overflow-auto">
                  <table className="w-full text-xs">
                    <thead><tr className="border-b bg-muted/40 text-left text-fg-muted [&>th]:px-2 [&>th]:py-1 [&>th]:font-medium"><th>Stage</th><th>Class</th><th>Record</th><th>Reason</th></tr></thead>
                    <tbody>{d.errors.map((e: any) => (
                      <tr key={e.id} className="border-b last:border-0 align-top [&>td]:px-2 [&>td]:py-1"><td>{e.stage}</td><td className="font-mono">{e.error_class}</td><td className="font-mono break-all">{e.record_ref ?? "—"}</td><td className="break-words">{e.message}</td></tr>
                    ))}</tbody>
                  </table>
                </div>
              </section>
            )}

            {can("evidence.read") || can("audit.read") ? (
              <details><summary className="cursor-pointer text-xs text-fg-muted hover:text-fg">Raw validation evidence</summary><JsonView value={d.evidence} className="mt-1.5" /></details>
            ) : null}
          </div>
        )}
    </Sheet>
  );
}
const yn = (v: boolean | null | undefined) => (v === null || v === undefined ? <span className="text-fg-subtle">not reached</span> : v ? "OK" : <span className="text-crit font-medium">Failed</span>);

export function DailyAssurance() {
  const names = useIntegrationNames();
  const [sp, setSp] = useSearchParams();
  const q = useQuery<ListResponse>({ queryKey: ["/assurance"], queryFn: () => api.get("/assurance"), refetchInterval: 60_000 });
  const status = (sp.get("status") ?? "").split(",").filter(Boolean);
  const type = (sp.get("type") ?? "").split(",").filter(Boolean);
  const text = sp.get("q") ?? "";
  const openId = sp.get("evidence");
  const set = (k: string, v: string) => {
    const nx = new URLSearchParams(sp);
    if (v) nx.set(k, v); else nx.delete(k);
    setSp(nx, { replace: true });
  };
  const d = q.data;
  const rows = useMemo(() => {
    const t = text.toLowerCase();
    return (d?.items ?? []).filter((r) => (!status.length || status.includes(r.status)) && (!type.length || type.includes(r.type_key)) && (!t || `${r.instance_name} ${r.category}`.toLowerCase().includes(t)));
  }, [d, status.join(), type.join(), text]); // eslint-disable-line react-hooks/exhaustive-deps
  const types = useMemo(() => [...new Set((d?.items ?? []).map((r) => r.type_key))].sort(), [d]);
  const ch = d?.inventory_changes_24h ?? {};

  return (
    <>
      <PageHeader title="Daily Assurance" description={d?.statement ?? "Whether S.A.M. collected, stored and evaluated its information completely. Independent of infrastructure health."} />
      {q.isLoading ? <div className="space-y-3"><Skeleton className="h-20" /><Skeleton className="h-72" /></div>
        : q.isError || !d ? <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>
        : (
          <>
            <div className="grid gap-3 grid-cols-2 md:grid-cols-3 xl:grid-cols-6 mb-3">
              <StatTile label="Overall data assurance" value={<AssuranceBadge status={d.overall} short className="text-sm" />} sub="worst status across enabled integrations" />
              <StatTile label="Collection completeness" value={d.completeness.pct === null ? "n/a" : `${d.completeness.pct}%`} sub={`${d.completeness.usable} of ${d.completeness.total} categories usable`} info={d.completeness.method} />
              <StatTile label="Failed / partial" value={(d.counts.failed ?? 0) + (d.counts.partial ?? 0)} tone={(d.counts.failed ?? 0) + (d.counts.partial ?? 0) ? "crit" : "default"} to="/daily-assurance?status=failed,partial" />
              <StatTile label="Stale / not collected" value={(d.counts.stale ?? 0) + (d.counts.not_collected ?? 0)} tone={(d.counts.stale ?? 0) + (d.counts.not_collected ?? 0) ? "stale" : "default"} to="/daily-assurance?status=stale,not_collected" />
              <StatTile label="Inventory changes (24h)" value={`+${ch.created ?? 0} / −${ch.missing ?? 0}`} to="/assets/changes" sub={`${ch.returned ?? 0} returned · missing records are flagged, not deleted`} />
              <StatTile label="Active exclusions" value={d.active_exclusions} sub="records excluded from checks by policy" />
            </div>

            <Card>
              <CardHeader title="Collection validation by integration and data category"
                description="Counts must reconcile at every stage: expected → received → processed → evaluated. Select a row for the supporting evidence." />
              <div className="flex flex-wrap items-center gap-2 px-3 py-2.5 border-b">
                <div className="relative"><Search className="absolute left-2 top-1/2 -translate-y-1/2 size-3.5 text-fg-subtle" aria-hidden />
                  <Input aria-label="Search" placeholder="Search instance or category…" className="h-7 w-56 pl-7 text-xs" value={text} onChange={(e) => set("q", e.target.value)} /></div>
                <Select aria-label="Status" className="h-7 w-auto text-xs" value={status.length === 1 ? status[0] : ""} onChange={(e) => set("status", e.target.value)}>
                  <option value="">{status.length > 1 ? `Status: ${status.length} selected` : "Status: any"}</option>
                  {Object.entries(ASSURANCE).map(([k, v]) => <option key={k} value={k}>{v.label} ({d.counts[k] ?? 0})</option>)}
                </Select>
                <Select aria-label="Integration" className="h-7 w-auto text-xs" value={type.length === 1 ? type[0] : ""} onChange={(e) => set("type", e.target.value)}>
                  <option value="">{type.length > 1 ? "Multiple integrations" : "Integration: any"}</option>
                  {types.map((t) => <option key={t} value={t}>{names[t] ?? t}</option>)}
                </Select>
                {(status.length > 0 || type.length > 0 || text) && <Button variant="ghost" size="sm" onClick={() => setSp(new URLSearchParams(), { replace: true })}>Clear</Button>}
              </div>
              {d.items.length === 0 ? (
                <EmptyState variant="no-records" title="No data categories are scheduled yet">Assurance results appear once an integration has been configured. Until data has been collected and validated, S.A.M. does not report anything as verified.</EmptyState>
              ) : rows.length === 0 ? <EmptyState variant="no-match" /> : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b bg-muted/40 text-left text-xs text-fg-muted [&>th]:px-3 [&>th]:h-8 [&>th]:font-medium [&>th]:whitespace-nowrap">
                        <th scope="col">Integration</th><th scope="col">Data category</th><th scope="col" className="text-right">Expected</th><th scope="col" className="text-right">Received</th>
                        <th scope="col" className="text-right">Processed</th><th scope="col" className="text-right">Evaluated</th><th scope="col" className="text-right">Previous</th><th scope="col" className="text-right">Change</th>
                        <th scope="col">Last success</th><th scope="col">Freshness</th><th scope="col">Validation status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((r) => (
                        <tr key={r.id} className={cn("border-b last:border-0 hover:bg-muted/40 cursor-pointer", !r.instance_enabled && "opacity-60")} onClick={(e) => { if (!(e.target as HTMLElement).closest("a,button")) set("evidence", String(r.id)); }}>
                          <td className="px-3 py-1.5 whitespace-nowrap"><div className="font-medium">{r.instance_name}</div><div className="text-2xs text-fg-subtle">{names[r.type_key] ?? r.type_key}{!r.instance_enabled && " · disabled"}</div></td>
                          <td className="px-3 whitespace-nowrap"><button type="button" className="hover:underline text-left" onClick={() => set("evidence", String(r.id))} aria-label={`${r.instance_name} ${titleCase(r.category)}: show evidence`}>{titleCase(r.category)}</button></td>
                          <td className="px-3 text-right tabular whitespace-nowrap">{n(r.expected_count)}{r.expected_count !== null && <span className="ml-1 text-2xs text-fg-subtle" title={BASIS[r.expected_basis]?.tip}>({BASIS[r.expected_basis]?.label ?? r.expected_basis})</span>}</td>
                          <td className={cn("px-3 text-right tabular", r.expected_basis === "source" && r.received_count !== null && r.received_count !== r.expected_count && "text-crit font-medium")}>{n(r.received_count)}</td>
                          <td className={cn("px-3 text-right tabular", r.persisted_count !== null && r.persisted_count !== r.processed_count && "text-crit font-medium")}>{n(r.processed_count)}</td>
                          <td className="px-3 text-right tabular whitespace-nowrap">{n(r.evaluated_count)}{r.excluded_count ? <span className="ml-1 text-2xs text-fg-subtle" title="Excluded by documented policy">+{r.excluded_count} excl.</span> : null}</td>
                          <td className="px-3 text-right tabular">{n(r.previous_count)}</td>
                          <td className="px-3 text-right tabular whitespace-nowrap">{r.pct_change === null ? <span className="text-fg-subtle">—</span> : <span className={cn(Math.abs(r.pct_change) >= 20 && "text-warn font-medium")}>{r.pct_change > 0 ? "+" : ""}{r.pct_change}%</span>}</td>
                          <td className="px-3 text-xs"><RelativeTime value={r.last_success_at} /></td>
                          <td className="px-3 text-xs tabular whitespace-nowrap">{formatMinutes(r.freshness_minutes)}</td>
                          <td className="px-3 whitespace-nowrap">
                            <AssuranceBadge status={r.status} short />
                            {r.exceptions.length > 0 && <span className="ml-2 text-xs text-warn tabular">{r.exceptions.length} exception{r.exceptions.length === 1 ? "" : "s"}</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
            <p className="mt-3 text-xs text-fg-muted max-w-4xl">
              <strong className="font-medium text-fg">Verified</strong> is only awarded when the source supplied an independent total and every stage reconciles.
              A clean collection without an independent total is shown as <em>independent verification unavailable</em>, never as verified.
              Daily evidence snapshots are kept under <Link to="/reports/daily" className="text-accent hover:underline">Daily Reports</Link>.
            </p>
          </>
        )}
      {openId && /^\d+$/.test(openId) && <Detail id={Number(openId)} onClose={() => set("evidence", "")} />}
    </>
  );
}
