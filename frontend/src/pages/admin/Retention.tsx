import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input } from "@/components/ui/input";
import { Card, CardHeader, PageHeader, RelativeTime } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatNumber, titleCase } from "@/lib/utils";
import { formatBytes, QueryBody, ReadOnlyNote, SimpleTable, Toggle, useAct } from "./shared";

const days = (d: number) => (d >= 365 ? `${d} days (~${Math.round(d / 30.44)} months)` : `${d} days`);

export function Retention() {
  const { can } = useAuth();
  const edit = can("retention.write");
  const q = useQuery<any>({ queryKey: ["/retention"], queryFn: () => api.get("/retention") });
  const [form, setForm] = useState<any>(null);
  const act = useAct();
  const g = q.data?.growth;
  return (
    <>
      <PageHeader title="Data Retention" description="How long each class of data is kept. Operational history, assurance evidence and audit records default to 36 months; high-frequency raw metrics are rolled up and removed sooner. Clean-up runs daily." />
      {!edit && <ReadOnlyNote permission="retention.write" what="retention policies" />}
      <QueryBody q={q}>{() => (<>
        <div className="grid gap-2.5 grid-cols-2 lg:grid-cols-4 mb-3">
          <StatTile label="Database size" value={formatBytes(g.database_bytes)} />
          <StatTile label="Estimated growth per day" value={formatBytes(g.estimated_growth_bytes_per_day)} info={g.method} />
          <StatTile label="Estimated growth over 36 months" value={formatBytes(g.estimated_growth_bytes_36_months)} sub="upper bound" info={g.method} />
          <StatTile label="Rows written in the last 24 h" value={formatNumber(Object.values<number>(g.rows_last_24h ?? {}).reduce((a, b) => a + Number(b), 0))}
            sub={Object.entries(g.rows_last_24h ?? {}).map(([k, v]) => `${formatNumber(Number(v))} ${k.replace(/_/g, " ")}`).join(" · ")} />
        </div>
        <div className="grid gap-3 xl:grid-cols-[3fr_2fr]">
          <Card>
            <CardHeader title="Retention policies" />
            <SimpleTable<any> rows={q.data.policies} rowKey={(p) => p.data_class} empty="No retention policies are defined."
              cols={[
                { header: "Data class", cell: (p) => <><span className="font-medium">{titleCase(p.data_class)}</span><span className="block text-xs text-fg-muted">{p.description}</span></> },
                { header: "Keep for", cell: (p) => days(p.retain_days) },
                { header: "Clean-up", cell: (p) => (p.enabled ? "Enabled" : <span className="text-warn font-medium">Disabled — grows without limit</span>) },
                { header: "Last run", cell: (p) => <RelativeTime value={p.last_run_at} /> },
                { header: "Removed last run", align: "right", cell: (p) => p.last_deleted == null ? "—" : `${formatNumber(p.last_deleted)}${["check_results", "metric_observations"].includes(p.data_class) ? " partition(s)" : " row(s)"}` },
                { header: "", align: "right", cell: (p) => edit && <Button size="sm" onClick={() => setForm({ data_class: p.data_class, retain_days: p.retain_days, enabled: p.enabled })}>Edit</Button> },
              ]} />
          </Card>
          <Card>
            <CardHeader title="Largest tables" description="Size includes indexes. Row counts are PostgreSQL planner estimates." />
            <SimpleTable<any> rows={(g.tables ?? []).slice(0, 15)} rowKey={(t) => t.relname} empty="No table statistics are available."
              cols={[
                { header: "Table", cell: (t) => <code className="font-mono text-xs">{t.relname}</code> },
                { header: "Size", align: "right", cell: (t) => formatBytes(t.bytes) },
                { header: "Rows (est.)", align: "right", cell: (t) => (t.rows < 0 ? "—" : formatNumber(t.rows)) },
              ]} />
          </Card>
        </div>
      </>)}</QueryBody>
      {form && (
        <Dialog open onOpenChange={() => setForm(null)} title={`Retention — ${titleCase(form.data_class)}`} description="Shortening a period permanently deletes older data at the next clean-up. The change is audited."
          footer={<><Button onClick={() => setForm(null)}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!(Number(form.retain_days) >= 7 && Number(form.retain_days) <= 3660)}
            onClick={async () => { const ok = await act.run(() => api.patch(`/retention/${form.data_class}`, { retain_days: Number(form.retain_days), enabled: form.enabled }), "Retention policy saved", ["/retention"]); if (ok) setForm(null); }}>Save</Button></>}>
          <div className="space-y-3">
            <Field label="Keep for (days)" required hint="7 to 3660. 36 months ≈ 1096 days.">{(i) => <Input id={i} type="number" min={7} max={3660} value={form.retain_days} onChange={(e) => setForm({ ...form, retain_days: e.target.value })} />}</Field>
            <Toggle label="Scheduled clean-up enabled" checked={form.enabled} onChange={(v) => setForm({ ...form, enabled: v })} />
            {["audit_logs", "daily_snapshots"].includes(form.data_class) && Number(form.retain_days) < 1096 && <p role="alert" className="rounded border border-warn/40 bg-warn-soft px-2.5 py-1.5 text-xs">This is audit or assurance evidence. Keeping it for less than 36 months may not meet your organisation's requirements.</p>}
          </div>
        </Dialog>
      )}
    </>
  );
}
