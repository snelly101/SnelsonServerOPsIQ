import { useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Play, PlugZap, Power, RefreshCw, Trash2, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { DataTable } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/empty-state";
import { Field, Input } from "@/components/ui/input";
import { Badge, Card, CardHeader, KeyValue, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { AssuranceBadge } from "@/components/ui/status";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatDateTime, formatNumber } from "@/lib/utils";
import { runColumns } from "./Integrations";
import { fieldErrors, SchemaForm } from "./SchemaForm";
import { CAPABILITY, ConfirmDialog, OpStatus, ReadOnlyNote, SimpleTable, Toggle, useAct, YesNo } from "./shared";

export function IntegrationDetail() {
  const { id } = useParams();
  const nav = useNavigate();
  const { can } = useAuth();
  const admin = can("integrations.write");
  const q = useQuery<any>({ queryKey: ["/integrations", id], queryFn: () => api.get(`/integrations/${id}`), refetchInterval: 30_000 });
  const meta = useMeta();
  const act = useAct();
  const [rotate, setRotate] = useState(false);
  const [del, setDel] = useState(false);
  const [testJob, setTestJob] = useState<string | null>(null);
  if (q.isLoading) return <div className="space-y-3"><Skeleton className="h-10 w-72" /><Skeleton className="h-64" /></div>;
  if (q.isError) return <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>;
  const i = q.data;
  const type = (meta.data?.integration_types ?? []).find((t: any) => t.type_key === i.type_key);
  const inv = ["/integrations", "/dashboard/summary"];
  const collect = (category: string | null) => act.run(() => api.post(`/integrations/${id}/collect`, { category, full: true }),
    `Collection queued${category ? ` for ${category}` : " for all categories"}. Results appear under Recent runs when a worker has processed it.`, ["/runs"]);
  const test = async () => { const r = await act.run(() => api.post<{ job_id: string }>(`/integrations/${id}/test`)); if (r?.job_id) setTestJob(r.job_id); };
  return (
    <>
      <PageHeader title={i.name}
        description={<>{i.display_name} · {i.enabled ? "collection enabled" : <span className="text-warn font-medium">collection disabled — existing issues are kept and its data will become stale</span>} · <Link className="text-accent hover:underline" to="/admin/integrations">All integrations</Link></>}
        actions={<>
          {admin && <Button onClick={test} loading={act.busy}><PlugZap />Test connection</Button>}
          {can("collect.trigger") && <Button onClick={() => collect(null)} disabled={act.busy}><Play />Collect now</Button>}
          {admin && <Button onClick={() => setRotate(true)}><KeyRound />Rotate credentials</Button>}
          {admin && <Button onClick={() => act.run(() => api.patch(`/integrations/${id}`, { enabled: !i.enabled }), i.enabled ? "Integration disabled" : "Integration enabled", inv)}><Power />{i.enabled ? "Disable" : "Enable"}</Button>}
          {admin && <Button variant="ghost" aria-label="Delete integration" onClick={() => setDel(true)}><Trash2 /></Button>}
        </>} />
      {!admin && <ReadOnlyNote permission="integrations.write" what="this integration" />}
      {!i.live_validated && (
        <p className="mb-3 flex items-start gap-2 rounded-md border border-warn/40 bg-warn-soft px-3.5 py-2 text-xs">
          <TriangleAlert className="size-4 text-warn shrink-0" aria-hidden />
          <span><span className="font-semibold text-warn">Connector not validated against a live system.</span> It was implemented from vendor documentation with mocked tests. Treat early results with care and compare with the source platform.{i.docs_verified && <span className="block text-fg-muted mt-0.5">Documentation basis: {i.docs_verified}</span>}</span>
        </p>
      )}
      {i.config?.verify_tls === false && <p role="status" className="mb-3 rounded-md border border-warn/40 bg-warn-soft px-3.5 py-2 text-xs text-warn">Warning: TLS certificate verification is switched off for this instance, so OpsIQ does not check that it is talking to the genuine server. Collection and data assurance results are not affected. To remove this warning, add the server’s certificate or your enterprise CA to the CA bundle and switch verification back on.</p>}

      <Tabs defaultValue="collection">
        <TabsList><TabsTrigger value="collection">Collection</TabsTrigger><TabsTrigger value="settings">Settings</TabsTrigger><TabsTrigger value="capabilities">Capabilities</TabsTrigger><TabsTrigger value="runs">Recent runs</TabsTrigger></TabsList>
        <TabsContent value="collection">
          <Card>
            <CardHeader title="Data categories and schedules" description="Each category is collected independently; a slow or failing category does not affect the others. Overlapping runs of the same category are prevented." />
            <SimpleTable<any> rows={i.schedules} rowKey={(s) => s.id} empty="This connector declares no data categories."
              cols={[
                { header: "Category", cell: (s) => <><span className="font-medium">{s.label}</span><span className="block text-xs text-fg-subtle font-mono">{s.category}</span></> },
                { header: "Records", align: "right", cell: (s) => formatNumber(s.records) },
                { header: "Data assurance", cell: (s) => <AssuranceBadge status={s.assurance_status} short /> },
                { header: "Last success", cell: (s) => <RelativeTime value={s.last_success_at} /> },
                { header: "Every (min)", cell: (s) => <NumCell disabled={!admin} value={s.interval_minutes} min={1} max={10080} label={`Interval for ${s.label}`} onSave={(v) => act.run(() => api.patch(`/schedules/${s.id}`, { interval_minutes: v }), "Schedule updated", ["/integrations"])} /> },
                { header: "Full reconcile (h)", cell: (s) => <NumCell disabled={!admin} value={s.full_every_hours} min={1} max={720} label={`Full reconciliation interval for ${s.label}`} onSave={(v) => act.run(() => api.patch(`/schedules/${s.id}`, { full_every_hours: v }), "Schedule updated", ["/integrations"])} /> },
                { header: "Scheduled", cell: (s) => <Toggle label={s.enabled ? "On" : "Off"} disabled={!admin} checked={s.enabled} onChange={(v) => act.run(() => api.patch(`/schedules/${s.id}`, { enabled: v }), "Schedule updated", ["/integrations"])} /> },
                { header: "Next run", cell: (s) => s.enabled && i.enabled ? <RelativeTime value={s.next_run_at} empty="pending" /> : <span className="text-fg-subtle">—</span> },
                { header: "", align: "right", cell: (s) => can("collect.trigger") && <Button size="sm" disabled={act.busy} onClick={() => collect(s.category)}><RefreshCw />Collect</Button> },
              ]} />
          </Card>
        </TabsContent>
        <TabsContent value="settings"><SettingsForm inst={i} schema={type?.config_schema} admin={admin} /></TabsContent>
        <TabsContent value="capabilities">
          <Card>
            <CardHeader title="Capabilities for this instance" description="Documented support, refined by what “Test connection” discovered for this product version and licence. Unsupported capabilities are never shown as healthy." />
            <SimpleTable<any> rows={i.capabilities} rowKey={(c) => c.key} empty="No capability information is available."
              cols={[
                { header: "Capability", cell: (c) => <span className="font-medium">{c.label}</span> },
                { header: "Status", cell: (c) => <span title={CAPABILITY[c.status]?.help}><OpStatus status={CAPABILITY[c.status]?.status ?? "unknown"} label={CAPABILITY[c.status]?.label ?? c.status} /></span> },
                { header: "Note", cell: (c) => <span className="text-xs text-fg-muted">{c.note || "—"}</span> },
                { header: "Discovered", cell: (c) => c.discovered_at ? <RelativeTime value={c.discovered_at} /> : <span className="text-xs text-fg-subtle">documented default</span> },
              ]} />
          </Card>
        </TabsContent>
        <TabsContent value="runs">
          <DataTable tableId="integration-runs" endpoint="/runs" baseParams={{ instance_id: id }} rowKey={(r: any) => r.id} columns={runColumns.filter((c) => c.id !== "instance")}
            defaultSort="-started_at" exportName={false} onRowClick={(r: any) => nav(`/admin/integrations/runs/${r.id}`)} refetchInterval={20_000}
            quickFilters={[{ id: "failed", label: "Failed attempts", filters: { status: "failed,abandoned" } }, { id: "partial", label: "Incomplete", filters: { status: "partial" } }]}
            emptyTitle="No collection has run for this instance yet" emptyBody="Use “Collect now”, or wait for the scheduler. Until a collection succeeds, its checks are unknown — never healthy." />
        </TabsContent>
      </Tabs>

      {rotate && <RotateDialog id={id!} fields={type?.secret_fields ?? []} set={i.secrets_fields} rotatedAt={i.secrets_rotated_at} onClose={() => setRotate(false)} />}
      {testJob && <TestDialog job={testJob} onClose={() => setTestJob(null)} />}
      <ConfirmDialog open={del} onOpenChange={setDel} title="Delete this integration?" danger confirmLabel="Delete integration" busy={act.busy}
        onConfirm={async () => { const ok = await act.run(() => api.del(`/integrations/${id}`), "Integration deleted", inv); if (ok) nav("/admin/integrations"); }}>
        <p>Collection stops and the stored credentials are destroyed. Collected history and issues are retained — open issues are <strong>not</strong> resolved by removing an integration.</p>
      </ConfirmDialog>
    </>
  );
}

function NumCell({ value, onSave, min, max, disabled, label }: { value: number; onSave: (v: number) => void; min: number; max: number; disabled?: boolean; label: string }) {
  const [v, setV] = useState(String(value));
  useEffect(() => setV(String(value)), [value]);
  const commit = () => { const n = Number(v); if (Number.isInteger(n) && n >= min && n <= max && n !== value) onSave(n); else setV(String(value)); };
  return <Input aria-label={label} type="number" className="h-7 w-20 tabular" min={min} max={max} disabled={disabled} value={v} onChange={(e) => setV(e.target.value)} onBlur={commit} onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />;
}

function SettingsForm({ inst, schema, admin }: { inst: any; schema: any; admin: boolean }) {
  const qc = useQueryClient();
  const [name, setName] = useState(inst.name);
  const [config, setConfig] = useState<Record<string, unknown>>(inst.config ?? {});
  const [timeout, setTimeoutS] = useState(inst.timeout_seconds);
  const [stale, setStale] = useState(inst.stale_after_minutes);
  const [conc, setConc] = useState(inst.max_concurrency);
  const [tol, setTol] = useState(inst.count_change_tolerance_pct);
  const [expected, setExpected] = useState<Record<string, string>>(Object.fromEntries(Object.entries(inst.expected_counts ?? {}).map(([k, v]) => [k, String(v)])));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const act = useAct();
  const [err, setErr] = useState("");
  const save = async () => {
    setErr(""); setErrors({});
    const exp = Object.fromEntries(Object.entries(expected).filter(([, v]) => v !== "").map(([k, v]) => [k, Number(v)]));
    try {
      await api.patch(`/integrations/${inst.id}`, { name, config, timeout_seconds: Number(timeout), stale_after_minutes: Number(stale), max_concurrency: Number(conc), count_change_tolerance_pct: Number(tol), expected_counts: exp });
      await qc.invalidateQueries({ queryKey: ["/integrations"] });
      act.run(async () => true, "Settings saved (change audited)");
    } catch (e) {
      const fe = e instanceof ApiError ? fieldErrors(e.detail) : {};
      setErrors(fe);
      setErr(Object.keys(fe).length ? "Some settings are not valid — see the highlighted fields." : (e as Error).message);
    }
  };
  return (
    <div className="grid gap-3 xl:grid-cols-2">
      <Card>
        <CardHeader title="Connection settings" description="Non-secret settings only. Credentials are managed with “Rotate credentials”." />
        <div className="p-3.5 space-y-3">
          <Field label="Instance name" required error={errors.name}>{(id) => <Input id={id} disabled={!admin} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
          {schema ? <SchemaForm schema={schema} value={config} onChange={setConfig} disabled={!admin} errors={errors} /> : <p className="text-sm text-fg-muted">The connector for this integration type is not installed, so its settings cannot be edited.</p>}
        </div>
      </Card>
      <div className="space-y-3">
        <Card>
          <CardHeader title="Collection behaviour" />
          <div className="grid grid-cols-2 gap-3 p-3.5">
            <Field label="Timeout (seconds)" hint="A collection exceeding this is recorded as failed">{(id) => <Input id={id} type="number" min={10} max={3600} disabled={!admin} value={timeout} onChange={(e) => setTimeoutS(e.target.value)} />}</Field>
            <Field label="Stale after (minutes)" hint="Data older than this is flagged stale in Daily Assurance">{(id) => <Input id={id} type="number" min={5} max={10080} disabled={!admin} value={stale} onChange={(e) => setStale(e.target.value)} />}</Field>
            <Field label="Max concurrent API requests">{(id) => <Input id={id} type="number" min={1} max={32} disabled={!admin} value={conc} onChange={(e) => setConc(e.target.value)} />}</Field>
            <Field label="Record-count change tolerance (%)" hint="Larger changes between collections raise an assurance exception">{(id) => <Input id={id} type="number" min={0} max={100} disabled={!admin} value={tol} onChange={(e) => setTol(e.target.value)} />}</Field>
          </div>
        </Card>
        <Card>
          <CardHeader title="Expected record counts" description="Optional, per category. A configured expectation is labelled as such in Daily Assurance — it is not treated as an independently verified source total." />
          <div className="grid grid-cols-2 gap-3 p-3.5">
            {inst.schedules.map((s: any) => (
              <Field key={s.category} label={s.label} hint={`currently ${formatNumber(s.records)}`}>{(id) => <Input id={id} type="number" min={0} disabled={!admin} placeholder="not set" value={expected[s.category] ?? ""} onChange={(e) => setExpected({ ...expected, [s.category]: e.target.value })} />}</Field>
            ))}
          </div>
        </Card>
        <Card>
          <CardHeader title="Credentials" />
          <div className="p-3.5">
            <KeyValue items={[
              ["Stored fields", inst.secrets_fields?.length ? inst.secrets_fields.map((f: string) => <Badge key={f} className="mr-1">{f}</Badge>) : <span className="text-warn">none set</span>],
              ["Last rotated", inst.secrets_rotated_at ? formatDateTime(inst.secrets_rotated_at) : null],
            ]} />
            <p className="mt-2 text-xs text-fg-subtle">Values are encrypted at rest and are never returned to the browser.</p>
          </div>
        </Card>
        {err && <p role="alert" className="rounded border border-crit/30 bg-crit-soft px-2.5 py-1.5 text-xs text-crit">{err}</p>}
        {admin && <div className="flex justify-end"><Button variant="primary" onClick={save} disabled={!name.trim()}>Save settings</Button></div>}
      </div>
    </div>
  );
}

function RotateDialog({ id, fields, set, rotatedAt, onClose }: { id: string; fields: string[]; set: string[]; rotatedAt: string | null; onClose: () => void }) {
  const [vals, setVals] = useState<Record<string, string>>({});
  const act = useAct();
  const filled = Object.fromEntries(Object.entries(vals).filter(([, v]) => v));
  const save = async () => { const ok = await act.run(() => api.post(`/integrations/${id}/credentials`, { secrets: filled, merge: true }), "Credentials rotated (audited). Run “Test connection” to confirm.", ["/integrations"]); if (ok) onClose(); };
  return (
    <Dialog open onOpenChange={onClose} title="Rotate credentials" description={rotatedAt ? `Last rotated ${formatDateTime(rotatedAt)}. Existing values are never displayed.` : "No credentials have been stored yet."}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!Object.keys(filled).length} onClick={save}>Save new credentials</Button></>}>
      {fields.length === 0 ? <p className="text-sm text-fg-muted">This integration type uses no credentials.</p> : (
        <div className="space-y-3">
          {fields.map((f) => (
            <Field key={f} label={f.replace(/_/g, " ")} hint={set.includes(f) ? "A value is stored. Leave blank to keep it." : "Not set"}>{(i) =>
              <Input id={i} type="password" autoComplete="new-password" placeholder={set.includes(f) ? "•••••••• (unchanged)" : ""} value={vals[f] ?? ""} onChange={(e) => setVals({ ...vals, [f]: e.target.value })} />}</Field>
          ))}
        </div>
      )}
    </Dialog>
  );
}

function TestDialog({ job, onClose }: { job: string; onClose: () => void }) {
  const [since] = useState(Date.now());
  const q = useQuery<any>({
    queryKey: ["/integrations/test-jobs", job], queryFn: () => api.get(`/integrations/test-jobs/${job}`), gcTime: 0,
    refetchInterval: (query) => (query.state.data?.status === "finished" || query.state.error ? false : 1500),
  });
  const st = q.data?.status;
  const waited = Math.round((Date.now() - since) / 1000);
  const r = q.data?.result;
  return (
    <Dialog open onOpenChange={onClose} title="Test connection" description="Runs on a background worker with the stored credentials. Nothing is changed on the target system." footer={<Button onClick={onClose}>Close</Button>}>
      {q.isError ? <p role="alert" className="text-sm text-crit">{(q.error as Error).message}</p>
        : st !== "finished" ? (
          <div className="text-sm" aria-live="polite">
            <p className="flex items-center gap-2"><span className="size-3.5 rounded-full border-2 border-accent border-r-transparent animate-spin" aria-hidden />{st === "running" ? "A worker is testing the connection…" : "Queued — waiting for a collection worker to pick this up…"}</p>
            {st !== "running" && waited >= 12 && <p className="mt-2 rounded border border-warn/40 bg-warn-soft px-2.5 py-1.5 text-xs">No worker has picked this up after {waited} s. Check that collection workers are running (Administration → Application Health). The result expires after 10 minutes.</p>}
          </div>
        ) : (
          <div className="space-y-3 text-sm">
            <KeyValue items={[
              ["Network connection", <YesNo value={r?.connection_ok} yes="Reachable" no="Failed" unknown="Not determined" />],
              ["Authentication", <YesNo value={r?.auth_ok} yes="Accepted" no="Rejected" unknown="Not determined" />],
              ["API permissions", <YesNo value={r?.permissions_ok} yes="Sufficient" no="Insufficient" unknown="Not determined" />],
              ["Product version", r?.product_version], ["Message", r?.message],
            ]} />
            {r?.missing_permissions?.length > 0 && (
              <div role="alert" className="rounded border border-warn/40 bg-warn-soft px-2.5 py-2"><p className="text-xs font-semibold text-warn mb-1">Missing permissions</p><ul className="list-disc pl-5 text-xs font-mono">{r.missing_permissions.map((p: string) => <li key={p}>{p}</li>)}</ul></div>
            )}
            {r?.detail?.capability_discovery_error && <p className="text-xs text-warn">Capability discovery failed: {r.detail.capability_discovery_error}</p>}
            {q.data.capabilities?.length > 0 && <p className="text-xs text-fg-muted">{q.data.capabilities.length} capabilities discovered — see the Capabilities tab.</p>}
          </div>
        )}
    </Dialog>
  );
}
