/** Reusable panels: instance strip, live checks, capability matrix, metric chart. */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Badge, Card, CardHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { AssuranceBadge, MaintenanceBadge, StateCount, StatusBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface InstanceRow {
  id: string; name: string; type_key: string; enabled: boolean;
  status?: { assets: number; checks: Record<string, number>; issues: { critical: number; warning: number }; last_attempt_at: string | null; last_success_at: string | null; next_run_at: string | null; assurance_status: string } | null;
}
export function useInstances(types: string[]) {
  const q = useQuery<InstanceRow[]>({ queryKey: ["/integrations"], queryFn: () => api.get("/integrations"), staleTime: 30_000 });
  return { ...q, instances: (q.data ?? []).filter((i) => types.includes(i.type_key)) };
}

/** One row per integration instance: health and data assurance shown separately, with data freshness. */
export function InstanceStrip({ instances, selected, onSelect, names }: { instances: InstanceRow[]; selected: string; onSelect: (id: string) => void; names: Record<string, string> }) {
  return (
    <div className="flex flex-wrap gap-2" role="group" aria-label="Integration instances">
      {instances.map((i) => {
        const s = i.status;
        const active = selected === i.id;
        return (
          <button key={i.id} type="button" aria-pressed={active} onClick={() => onSelect(active ? "" : i.id)}
            title={active ? "Showing this instance only - click to show all" : "Filter the page to this instance"}
            className={cn("rounded-md border bg-surface px-3 py-2 text-left min-w-[230px] hover:border-border-strong transition-colors", active ? "border-accent ring-1 ring-accent/40" : "border-border")}>
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-medium truncate">{i.name}</span>
              {!i.enabled && <Badge tone="outline">Disabled</Badge>}
            </div>
            <div className="text-2xs text-fg-subtle truncate">{names[i.type_key] ?? i.type_key}</div>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1">
              <AssuranceBadge status={s?.assurance_status ?? "not_collected"} short />
              <span className="flex items-center gap-2">
                <StateCount state="critical" count={s?.checks?.critical ?? 0} />
                <StateCount state="warning" count={s?.checks?.warning ?? 0} />
                <StateCount state="unknown" count={(s?.checks?.unknown ?? 0) + (s?.checks?.stale ?? 0)} />
                <StateCount state="healthy" count={s?.checks?.healthy ?? 0} />
              </span>
            </div>
            <div className="mt-1 text-2xs text-fg-muted">Last successful collection: <RelativeTime value={s?.last_success_at} /></div>
          </button>
        );
      })}
    </div>
  );
}

export interface DailyCheckItem {
  check_id: string; check_key: string; check: string; description: string; group: string; integration_type: string; instance_id: string; instance: string;
  state: string; assessed: number; affected: number; excluded: number; unknown: number; in_maintenance: boolean; evaluated_at: string;
  evidence: Record<string, any>; origin: string; issue_count: number;
}
export function useLiveChecks() {
  return useQuery<{ items: DailyCheckItem[] }>({ queryKey: ["/daily/checks"], queryFn: () => api.get("/daily/checks"), staleTime: 30_000, refetchInterval: 120_000 });
}
const ORDER = ["critical", "warning", "stale", "unknown", "healthy", "not_applicable"];

/** Live check results (same source as Daily Checks) filtered to a domain. */
export function ChecksPanel({ filter, title = "Health checks", emptyText }: { filter: (c: DailyCheckItem) => boolean; title?: string; emptyText?: string }) {
  const q = useLiveChecks();
  if (q.isLoading) return <Skeleton className="h-40" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  const items = (q.data?.items ?? []).filter(filter).sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || a.check.localeCompare(b.check));
  return (
    <Card>
      <CardHeader title={title} description="Technical result of each configured check. Unknown, stale and not-applicable results are never counted as healthy." />
      {items.length === 0 ? <EmptyState variant="no-records" title="No check results">{emptyText ?? "No checks have been evaluated for this area yet. Results appear after the first successful collection."}</EmptyState> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="border-b text-left text-xs text-fg-muted [&>th]:px-3.5 [&>th]:py-1.5 [&>th]:font-medium">
              <th>Check</th><th>Instance</th><th>Result</th><th className="text-right">Affected / assessed</th><th>Detail</th><th>Evaluated</th>
            </tr></thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.check_id + c.instance_id} className="border-b last:border-0 [&>td]:px-3.5 [&>td]:py-1.5 align-top">
                  <td><Link className="font-medium hover:underline" to={`/admin/checks/${c.check_id}`}>{c.check}</Link>{c.origin === "native" && <Badge tone="outline" className="ml-1.5">Vendor-native</Badge>}</td>
                  <td className="text-fg-muted">{c.instance}</td>
                  <td><span className="inline-flex items-center gap-1.5"><StatusBadge state={c.state} />{c.in_maintenance && <MaintenanceBadge />}</span></td>
                  <td className="text-right tabular">
                    {c.affected > 0 ? <Link className="text-accent hover:underline" to={`/issues?state=active&check_id=${c.check_id}&instance_id=${c.instance_id}`}>{c.affected}</Link> : c.affected} / {c.assessed}
                    {c.excluded > 0 && <span className="text-fg-subtle"> · {c.excluded} excluded</span>}
                  </td>
                  <td className="text-xs text-fg-muted max-w-sm"><ClampedText text={c.evidence?.explanation || ""} /></td>
                  <td><RelativeTime value={c.evaluated_at} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

const CAP: Record<string, { label: string; cls: string }> = {
  supported: { label: "Supported", cls: "bg-ok-soft text-ok" },
  limited: { label: "Supported with limitations", cls: "bg-warn-soft text-warn" },
  licence_required: { label: "Requires additional licence", cls: "bg-info-soft text-info" },
  secondary_method: { label: "Needs secondary collection method", cls: "bg-info-soft text-info" },
  unsupported: { label: "Not supported", cls: "bg-unknown-soft text-unknown" },
  unknown: { label: "Not determined", cls: "bg-unknown-soft text-unknown" },
};
export function CapabilityBadge({ status }: { status: string }) {
  const d = CAP[status] ?? CAP.unknown;
  return <Badge className={d.cls}>{d.label}</Badge>;
}
export interface CapabilityType { type_key: string; display_name: string; docs_verified: string; live_validated: boolean; capabilities: { key: string; label: string; status: string; note: string; instances: { instance: string; status: string; note: string }[] }[] }
export function useCapabilities() {
  return useQuery<CapabilityType[]>({ queryKey: ["/capability-matrix"], queryFn: () => api.get("/capability-matrix"), staleTime: 5 * 60_000 });
}

/** What each connector can and cannot provide. Unsupported items are stated explicitly - they are not healthy. */
export function CapabilityPanel({ types, filter, onlyLimited }: { types: string[]; filter?: (key: string, label: string) => boolean; onlyLimited?: boolean }) {
  const q = useCapabilities();
  if (q.isLoading) return <Skeleton className="h-40" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  const rows = (q.data ?? []).filter((t) => types.includes(t.type_key));
  return (
    <div className="space-y-3">
      {rows.map((t) => {
        const caps = t.capabilities.filter((c) => (!filter || filter(c.key, c.label)) && (!onlyLimited || c.status !== "supported"));
        return (
          <Card key={t.type_key}>
            <CardHeader title={`${t.display_name} - capabilities and limitations`}
              description={<>{t.live_validated ? "Validated against a live system." : "Not yet validated against a live system."} {t.docs_verified}</>} />
            {caps.length === 0 ? <p className="px-3.5 py-3 text-sm text-fg-muted">No {onlyLimited ? "limitations" : "capabilities"} recorded for this view.</p> : (
              <table className="w-full text-sm">
                <tbody>
                  {caps.map((c) => (
                    <tr key={c.key} className="border-b last:border-0 [&>td]:px-3.5 [&>td]:py-1.5 align-top">
                      <td className="w-[32%] font-medium">{c.label}</td>
                      <td className="w-[210px]">
                        <CapabilityBadge status={c.status} />
                        {c.instances.filter((i) => i.status !== c.status).map((i) => <div key={i.instance} className="mt-1 text-2xs text-fg-muted">{i.instance}: <CapabilityBadge status={i.status} /></div>)}
                      </td>
                      <td className="text-xs text-fg-muted">{c.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Card>
        );
      })}
      {rows.length === 0 && <EmptyState variant="no-records" title="No connector information" />}
    </div>
  );
}

/** Long explanations stay on two lines until asked for: a note must not take over the table. */
export function ClampedText({ text, limit = 110 }: { text: string; limit?: number }) {
  const [open, setOpen] = useState(false);
  if (text.length <= limit) return <>{text}</>;
  return (
    <span>
      {open ? text : `${text.slice(0, limit).trimEnd()}…`}{" "}
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="whitespace-nowrap font-medium text-accent hover:underline">{open ? "Show less" : "Show more"}</button>
    </span>
  );
}
