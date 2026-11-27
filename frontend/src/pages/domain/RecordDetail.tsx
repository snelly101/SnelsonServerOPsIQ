/** Source record detail: everything one platform reported about one object, with history. */
import { useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Select } from "@/components/ui/input";
import { Badge, Card, CardHeader, JsonView, KeyValue, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { SeverityBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { useIntegrationNames } from "@/lib/queries";
import { formatDateTime, titleCase } from "@/lib/utils";
import { assetTypeLabel, Dash, type Rec } from "./shared";

interface Rel { relation: string; kind: string; source_id: string; record_id: number | null; name: string | null }
interface Detail extends Rec {
  changes: { changed_at: string; change_type: string; diff: Record<string, any>; run_id: string | null }[];
  relationships: { outgoing: Rel[]; incoming: Rel[] };
  issues: { id: string; ref: number; title: string; severity: string; technical_state: string; workflow_state: string; last_detected_at: string }[];
  metrics: string[];
}

const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
export function AttrValue({ k, v }: { k: string; v: any }) {
  if (v === null || v === undefined || v === "") return <Dash />;
  if (typeof v === "boolean") return <>{v ? "Yes" : "No"}</>;
  if (typeof v === "string" && (k.endsWith("_at") || ISO.test(v)) && !isNaN(Date.parse(v))) return <span>{formatDateTime(v)} <span className="text-fg-subtle">(<RelativeTime value={v} />)</span></span>;
  if (typeof v === "number" && k.endsWith("_pct")) return <span className="tabular">{Math.round(v * 10) / 10}%</span>;
  if (Array.isArray(v) && v.every((x) => typeof x !== "object")) return <>{v.length ? v.join(", ") : <Dash />}</>;
  if (typeof v === "object") return <JsonView value={v} className="max-h-48" />;
  return <span className="break-words">{String(v)}</span>;
}

export function DiffView({ diff }: { diff: Record<string, any> }) {
  const keys = Object.keys(diff ?? {});
  if (!keys.length) return null;
  const line = (k: string, d: any) => (
    <div key={k} className="grid grid-cols-[minmax(120px,28%)_1fr] gap-2 text-xs">
      <span className="text-fg-muted truncate">{k.replace(/^_/, "")}</span>
      <span className="min-w-0 break-words"><span className="text-fg-subtle line-through">{d?.old === null || d?.old === undefined ? "not set" : typeof d.old === "object" ? JSON.stringify(d.old) : String(d.old)}</span>{" → "}
        <span>{d?.new === null || d?.new === undefined ? "not set" : typeof d.new === "object" ? JSON.stringify(d.new) : String(d.new)}</span></span>
    </div>
  );
  return <div className="mt-1 space-y-0.5">{keys.flatMap((k) => (k === "_identifiers" ? Object.entries(diff[k]).map(([ik, d]) => line(`identifier ${ik}`, d)) : [line(k, diff[k])]))}</div>;
}

const CHANGE_LABEL: Record<string, string> = { created: "First seen", updated: "Changed", missing: "No longer returned by source", returned: "Returned by source again" };

function MetricPanel({ recordId, metrics }: { recordId: number; metrics: string[] }) {
  const [metric, setMetric] = useState(metrics[0]);
  const [hours, setHours] = useState(24);
  const q = useQuery<{ granularity: string; points: { ts: string; value: number; min?: number; max?: number }[] }>({
    queryKey: ["/metrics", recordId, metric, hours], queryFn: () => api.get("/metrics", { record_id: recordId, metric, hours }),
  });
  const fmt = (t: string) => new Intl.DateTimeFormat("en-GB", hours <= 72 ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short" }).format(new Date(t));
  return (
    <Card>
      <CardHeader title="Metrics" description={q.data ? `Granularity: ${q.data.granularity === "raw" ? "each collection" : `${q.data.granularity}ly average`}` : undefined}
        actions={<>
          <Select aria-label="Metric" value={metric} onChange={(e) => setMetric(e.target.value)} className="w-52">{metrics.map((m) => <option key={m} value={m}>{titleCase(m)}</option>)}</Select>
          <Select aria-label="Period" value={hours} onChange={(e) => setHours(Number(e.target.value))} className="w-32">
            <option value={24}>24 hours</option><option value={72}>3 days</option><option value={168}>7 days</option><option value={720}>30 days</option><option value={2160}>90 days</option>
          </Select></>} />
      <div className="p-3">
        {q.isLoading ? <Skeleton className="h-44" /> : q.isError ? <ErrorState error={q.error} retry={() => q.refetch()} />
          : !q.data?.points.length ? <EmptyState variant="no-records" title="No observations in this period" className="py-6">Longer periods use hourly or daily roll-ups, which are produced after raw points have been collected for a while.</EmptyState> : (
            <div style={{ height: 190 }}>
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={q.data.points} margin={{ top: 6, right: 8, bottom: 0, left: -12 }}>
                  <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="2 4" vertical={false} />
                  <XAxis dataKey="ts" tickFormatter={fmt} tick={{ fontSize: 11, fill: "hsl(var(--fg-subtle))" }} stroke="hsl(var(--border))" minTickGap={40} />
                  <YAxis tick={{ fontSize: 11, fill: "hsl(var(--fg-subtle))" }} stroke="hsl(var(--border))" domain={metric.endsWith("_pct") ? [0, 100] : ["auto", "auto"]} />
                  <RTooltip labelFormatter={(t) => formatDateTime(String(t))} formatter={(v: any) => [Math.round(Number(v) * 100) / 100, titleCase(metric)]}
                    contentStyle={{ background: "hsl(var(--raised))", border: "1px solid hsl(var(--border))", borderRadius: 5, fontSize: 12 }} />
                  <Line type="monotone" dataKey="value" stroke="hsl(var(--accent))" strokeWidth={1.75} dot={false} isAnimationActive={false} connectNulls={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
      </div>
    </Card>
  );
}

function RelList({ title, rels, empty }: { title: string; rels: Rel[]; empty: string }) {
  return (
    <div>
      <h3 className="mb-1 text-xs font-medium text-fg-muted">{title}</h3>
      {rels.length === 0 ? <p className="text-xs text-fg-subtle">{empty}</p> : (
        <ul className="space-y-1 text-sm">{rels.map((r, i) => (
          <li key={i} className="flex items-center gap-2">
            <Badge tone="outline">{titleCase(r.relation)}</Badge>
            {r.record_id ? <Link className="text-accent hover:underline truncate" to={`/records/${r.record_id}`}>{r.name || r.source_id}</Link> : <span className="truncate" title="The related object has not been collected">{r.source_id}</span>}
            <span className="text-2xs text-fg-subtle">{titleCase(r.kind)}</span>
          </li>
        ))}</ul>
      )}
    </div>
  );
}

export function RecordDetail() {
  const { id } = useParams();
  const names = useIntegrationNames();
  const q = useQuery<Detail>({ queryKey: ["/records", id], queryFn: () => api.get(`/records/${id}`) });
  if (q.isLoading) return <div className="space-y-3"><Skeleton className="h-10 w-80" /><Skeleton className="h-64" /></div>;
  if (q.isError) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  const r = q.data!;
  const attrs = Object.entries(r.attributes ?? {}).sort(([a], [b]) => a.localeCompare(b));
  const simple = attrs.filter(([, v]) => v === null || typeof v !== "object" || (Array.isArray(v) && v.every((x) => typeof x !== "object")));
  const complex = attrs.filter(([k]) => !simple.some(([s]) => s === k));
  const drill: { label: string; to: string }[] = [];
  if (r.integration_type === "vmware_vcenter" && r.kind === "esxi_host") drill.push({ label: "Virtual machines on this host", to: `/infrastructure/vmware?tab=vms&instance_id=${r.instance_id}&f.host_moref=${encodeURIComponent(r.source_id)}` });
  if (r.integration_type === "vmware_vcenter" && r.kind === "cluster") drill.push({ label: "Hosts in this cluster", to: `/infrastructure/vmware?tab=hosts&instance_id=${r.instance_id}&f.cluster_moref=${encodeURIComponent(r.source_id)}` });
  return (
    <>
      <PageHeader title={r.name || r.source_id}
        description={<>{titleCase(r.kind)} reported by <span className="font-medium text-fg">{r.instance_name}</span> ({names[r.integration_type] ?? r.integration_type})</>}
        actions={<>
          {r.asset_id && <Link to={`/assets/${r.asset_id}`} className="text-sm font-medium text-accent hover:underline">Open unified asset</Link>}
          {r.source_url && /^https:\/\//i.test(r.source_url) && <a href={r.source_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-sm font-medium text-accent hover:underline">Open in source <ExternalLink className="size-3.5" /></a>}
        </>} />
      {r.missing_since && (
        <div role="status" className="mb-3 rounded border border-unknown/30 bg-unknown-soft px-3 py-2 text-sm text-unknown">
          This object has not been returned by the source since {formatDateTime(r.missing_since)}. The values below are the last ones collected; it has not been deleted, and any open issues for it cannot be confirmed as fixed.
        </div>
      )}
      <div className="grid gap-3 xl:grid-cols-3">
        <div className="space-y-3 xl:col-span-2">
          <Card>
            <CardHeader title="Attributes" description={<>As reported by {r.instance_name}. Collected <RelativeTime value={r.last_seen_at} />, last changed <RelativeTime value={r.last_changed_at} />. “—” means the source did not provide a value.</>} />
            <div className="p-3.5">
              {attrs.length === 0 ? <p className="text-sm text-fg-muted">The source reported no attributes for this object.</p>
                : <KeyValue columns={2} items={simple.map(([k, v]) => [titleCase(k), <AttrValue key={k} k={k} v={v} />])} />}
              {complex.map(([k, v]) => <div key={k} className="mt-3"><div className="mb-1 text-xs text-fg-muted">{titleCase(k)}</div><JsonView value={v} /></div>)}
            </div>
          </Card>
          {r.metrics.length > 0 && <MetricPanel recordId={r.id} metrics={r.metrics} />}
          <Card>
            <CardHeader title="Change history" description="Recorded only when the source data actually changed (latest 100)." />
            {r.changes.length === 0 ? <EmptyState variant="no-records" title="No changes recorded" className="py-6" /> : (
              <ol className="divide-y divide-border/60">{r.changes.map((c, i) => (
                <li key={i} className="px-3.5 py-2">
                  <div className="flex items-center justify-between gap-3 text-sm"><span className="font-medium">{CHANGE_LABEL[c.change_type] ?? titleCase(c.change_type)}</span>
                    <span className="text-xs text-fg-muted">{formatDateTime(c.changed_at)}{c.run_id && <> · <Link className="text-accent hover:underline" to={`/admin/integrations/runs/${c.run_id}`}>collection run</Link></>}</span></div>
                  <DiffView diff={c.diff} />
                </li>
              ))}</ol>
            )}
          </Card>
        </div>
        <div className="space-y-3">
          <Card>
            <CardHeader title="Source" />
            <div className="p-3.5">
              <KeyValue items={[
                ["Integration", names[r.integration_type] ?? r.integration_type],
                ["Instance", <Link key="i" className="text-accent hover:underline" to={`/admin/integrations/${r.instance_id}`}>{r.instance_name}</Link>],
                ["Record kind", titleCase(r.kind)], ["Category", titleCase(r.category)], ["Source ID", <span key="s" className="font-mono text-xs break-all">{r.source_id}</span>],
                ["Asset type", r.asset_type ? assetTypeLabel(r.asset_type) : "Not an inventory record"],
                ["First seen", formatDateTime(r.first_seen_at)], ["Last collected", formatDateTime(r.last_seen_at)], ["Last changed", formatDateTime(r.last_changed_at)],
              ]} />
            </div>
          </Card>
          {Object.keys(r.identifiers ?? {}).length > 0 && (
            <Card><CardHeader title="Identifiers" description="Used as matching anchors for asset correlation." />
              <div className="p-3.5"><KeyValue items={Object.entries(r.identifiers).map(([k, v]) => [titleCase(k), <span key={k} className="font-mono text-xs break-all">{v}</span>])} /></div></Card>
          )}
          <Card>
            <CardHeader title="Relationships" />
            <div className="space-y-3 p-3.5">
              {drill.map((d) => <Link key={d.to} to={d.to} className="block text-sm font-medium text-accent hover:underline">{d.label} →</Link>)}
              <RelList title="This object" rels={r.relationships.outgoing} empty="No outgoing relationships reported." />
              <RelList title="Objects referring to this one" rels={r.relationships.incoming} empty="None." />
            </div>
          </Card>
          <Card>
            <CardHeader title="Issues" description="Issues raised against this object (latest 50)." />
            {r.issues.length === 0 ? <p className="px-3.5 py-3 text-sm text-fg-muted">No issues recorded for this object.</p> : (
              <ul className="divide-y divide-border/60">{r.issues.map((i) => (
                <li key={i.id} className="flex items-center gap-2 px-3.5 py-1.5 text-sm">
                  <SeverityBadge severity={i.severity} compact />
                  <Link to={`/issues/${i.id}`} className="min-w-0 truncate hover:underline">{i.title}</Link>
                  <Badge tone="outline" className="ml-auto">{i.technical_state === "resolved" ? "Resolved" : i.technical_state === "unknown" ? "Unknown" : "Open"}</Badge>
                </li>
              ))}</ul>
            )}
          </Card>
        </div>
      </div>
    </>
  );
}
