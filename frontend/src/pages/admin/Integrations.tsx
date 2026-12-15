import { useQuery } from "@tanstack/react-query";
import { CircleAlert, Plus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { DataTable, type Column } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Field, Input } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader, RelativeTime } from "@/components/ui/misc";
import { AssuranceBadge, StateCount } from "@/components/ui/status";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatDateTime, formatNumber } from "@/lib/utils";
import { fieldErrors, schemaDefaults, SchemaForm } from "./SchemaForm";
import { CAPABILITY, formatMs, OpStatus, QueryBody, ReadOnlyNote, RunStatus, SimpleTable, Toggle } from "./shared";

export function Integrations() {
  const { can } = useAuth();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") ?? "instances";
  const [add, setAdd] = useState(false);
  const q = useQuery<any[]>({ queryKey: ["/integrations"], queryFn: () => api.get("/integrations"), refetchInterval: 60_000 });
  const meta = useMeta();
  const names: Record<string, string> = Object.fromEntries((meta.data?.integration_types ?? []).map((t: any) => [t.type_key, t.display_name]));
  return (
    <>
      <PageHeader title="Integrations" description="Connections to infrastructure and cloud platforms. All integrations are read-only; collection runs on background workers and never from your browser."
        actions={can("integrations.write") && <Button variant="primary" onClick={() => setAdd(true)}><Plus />Add integration</Button>} />
      <Tabs value={tab} onValueChange={(v) => setSp(v === "instances" ? {} : { tab: v }, { replace: true })}>
        <TabsList><TabsTrigger value="instances">Instances</TabsTrigger><TabsTrigger value="log">Collection log</TabsTrigger><TabsTrigger value="capabilities">Capability matrix</TabsTrigger></TabsList>
        <TabsContent value="instances">
          {!can("integrations.write") && <ReadOnlyNote permission="integrations.write" what="integrations" />}
          <Card>
            <QueryBody q={q}>{() => (
              <SimpleTable<any> rows={q.data!} rowKey={(r) => r.id} onRowClick={(r) => nav(`/admin/integrations/${r.id}`)}
                empty="No integrations are configured. S.A.M. shows no infrastructure data until a platform is connected — nothing is simulated."
                cols={[
                  { header: "Instance", cell: (r) => <><Link to={`/admin/integrations/${r.id}`} className="font-medium hover:underline" onClick={(e) => e.stopPropagation()}>{r.name}</Link><span className="block text-xs text-fg-subtle">{names[r.type_key] ?? r.type_key}</span></> },
                  { header: "State", cell: (r) => r.enabled ? <OpStatus status="ok" label="Enabled" /> : <OpStatus status="unknown" label="Disabled" /> },
                  { header: "Assets", align: "right", cell: (r) => formatNumber(r.status?.assets ?? 0) },
                  { header: "Checks", cell: (r) => <span className="inline-flex gap-2.5">{["healthy", "warning", "critical", "unknown", "stale"].map((s) => <StateCount key={s} state={s} count={r.status?.checks?.[s] ?? 0} />)}</span> },
                  { header: "Open issues", cell: (r) => <span className="inline-flex gap-2.5"><StateCount state="critical" count={r.status?.issues?.critical ?? 0} /><StateCount state="warning" count={r.status?.issues?.warning ?? 0} /></span> },
                  { header: "Last attempt", cell: (r) => <RelativeTime value={r.status?.last_attempt_at} /> },
                  { header: "Last success", cell: (r) => <RelativeTime value={r.status?.last_success_at} /> },
                  { header: "Next run", cell: (r) => r.enabled ? <RelativeTime value={r.status?.next_run_at} empty="not scheduled" /> : <span className="text-fg-subtle">—</span> },
                  { header: "Data assurance", cell: (r) => <AssuranceBadge status={r.status?.assurance_status ?? "not_collected"} short /> },
                  { header: "Credentials", cell: (r) => r.secrets_fields?.length ? <span className="text-xs text-fg-muted">set · rotated <RelativeTime value={r.secrets_rotated_at} /></span> : <span className="inline-flex items-center gap-1 text-xs text-warn"><CircleAlert className="size-3.5" aria-hidden />not set</span> },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
        <TabsContent value="log"><CollectionLog instances={q.data ?? []} /></TabsContent>
        <TabsContent value="capabilities"><CapabilityMatrix /></TabsContent>
      </Tabs>
      {add && <AddWizard types={meta.data?.integration_types ?? []} onClose={() => setAdd(false)} onCreated={(id) => nav(`/admin/integrations/${id}`)} />}
    </>
  );
}

function AddWizard({ types, onClose, onCreated }: { types: any[]; onClose: () => void; onCreated: (id: string) => void }) {
  const [step, setStep] = useState(0);
  const [type, setType] = useState<any>(null);
  const [name, setName] = useState("");
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [enabled, setEnabled] = useState(true);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pick = (t: any) => { setType(t); setConfig(schemaDefaults(t.config_schema)); setSecrets({}); setStep(1); };
  const create = async () => {
    setBusy(true); setError(""); setErrors({});
    try {
      const s = Object.fromEntries(Object.entries(secrets).filter(([, v]) => v));
      const r = await api.post<any>("/integrations", { type_key: type.type_key, name: name.trim(), enabled, config, secrets: Object.keys(s).length ? s : null });
      onCreated(r.id);
    } catch (e) {
      const fe = e instanceof ApiError ? fieldErrors(e.detail) : {};
      setErrors(fe);
      setError(Object.keys(fe).length ? "Some settings are not valid — see the highlighted fields." : (e as Error).message);
    } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={onClose} size="lg" title={step === 0 ? "Add integration" : `Add ${type.display_name}`}
      description={step === 0 ? "Choose the platform to connect. Multiple instances of every type are supported." : "Credentials are encrypted before storage and are never shown again."}
      footer={step === 1 && <><Button onClick={() => setStep(0)}>Back</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={create}>Create integration</Button></>}>
      {step === 0 ? (
        types.length === 0 ? <EmptyState variant="error">No connector types are available.</EmptyState> : (
          <ul className="grid gap-2 sm:grid-cols-2">
            {types.map((t) => (
              <li key={t.type_key}>
                <button type="button" onClick={() => pick(t)} className="w-full text-left rounded-md border border-border p-2.5 hover:border-accent hover:bg-accent-soft/40">
                  <span className="flex items-center justify-between gap-2"><span className="font-medium text-sm">{t.display_name}</span>{!t.live_validated && <Badge tone="outline">not live-validated</Badge>}</span>
                  <span className="block text-xs text-fg-muted">{t.vendor} · {t.categories.length} data categor{t.categories.length === 1 ? "y" : "ies"}</span>
                </button>
              </li>
            ))}
          </ul>
        )
      ) : (
        <div className="space-y-4">
          {!type.live_validated && (
            <p className="rounded border border-warn/40 bg-warn-soft px-3 py-2 text-xs">
              <span className="font-semibold text-warn">Not yet validated against a live system.</span> This connector was implemented from vendor documentation and tested with mocked responses. Use “Test connection” after creating it and review the first collections in Daily Assurance.
              {type.docs_verified && <span className="block mt-1 text-fg-muted">Documentation basis: {type.docs_verified}</span>}
            </p>
          )}
          <Field label="Instance name" required hint="Shown throughout S.A.M., e.g. “vCenter – Production”" error={errors.name}>{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} autoFocus />}</Field>
          <section><h3 className="label mb-2">{type.uploaded ? "Settings" : "Connection settings"}</h3><SchemaForm schema={type.config_schema} value={config} onChange={setConfig} errors={errors} /></section>
          {type.uploaded ? <p className="rounded border border-border bg-muted/40 px-3 py-2 text-xs text-fg-muted">This source has no API: there is nothing to connect to and no credentials. After adding it, upload its exported file on the next screen.</p> : <section>
            <h3 className="label mb-2">Credentials (write-only)</h3>
            {type.secret_fields.length === 0 ? <p className="text-sm text-fg-muted">This integration needs no credentials.</p> : (
              <div className="space-y-3">
                {type.secret_fields.map((f: string) => (
                  <Field key={f} label={f.replace(/_/g, " ")} hint="Stored encrypted; never returned to the browser or written to logs.">{(id) =>
                    <Input id={id} type="password" autoComplete="new-password" value={secrets[f] ?? ""} onChange={(e) => setSecrets({ ...secrets, [f]: e.target.value })} />}</Field>
                ))}
              </div>
            )}
          </section>}
          {!type.uploaded && <Toggle label="Enable scheduled collection immediately" checked={enabled} onChange={setEnabled} hint="Default frequency is every 15 minutes per data category; adjust on the next screen." />}
          {error && <p role="alert" className="rounded border border-crit/30 bg-crit-soft px-2.5 py-1.5 text-xs text-crit">{error}</p>}
        </div>
      )}
    </Dialog>
  );
}

interface Run { id: string; instance_id: string; instance_name: string; type_key: string; category: string; trigger: string; status: string; stage: string; is_full: boolean; started_at: string; duration_ms: number | null; received_count: number; rejected_count: number; request_count: number; retry_count: number; error_class: string | null; error_message: string | null; warnings: string[] }

export const runColumns: Column<Run>[] = [
  { id: "started", header: "Started", sortKey: "started_at", pinned: true, width: 165, cell: (r) => <Link className="hover:underline" to={`/admin/integrations/runs/${r.id}`} onClick={(e) => e.stopPropagation()}>{formatDateTime(r.started_at)}</Link> },
  { id: "instance", header: "Instance", sortKey: "instance", width: 200, cell: (r) => r.instance_name },
  { id: "category", header: "Category", width: 150, cell: (r) => r.category },
  { id: "status", header: "Result", sortKey: "status", width: 110, cell: (r) => <RunStatus status={r.status} /> },
  { id: "trigger", header: "Trigger", width: 100, cell: (r) => <>{r.trigger}{!r.is_full && <span className="text-fg-subtle"> · incremental</span>}</> },
  { id: "duration", header: "Duration", sortKey: "duration_ms", align: "right", width: 100, cell: (r) => formatMs(r.duration_ms) },
  { id: "received", header: "Received", sortKey: "received_count", align: "right", width: 95, cell: (r) => formatNumber(r.received_count) },
  { id: "rejected", header: "Rejected", align: "right", width: 90, cell: (r) => <span className={r.rejected_count ? "text-warn font-medium" : ""}>{r.rejected_count}</span> },
  { id: "requests", header: "API requests", align: "right", width: 110, defaultHidden: true, cell: (r) => `${r.request_count}${r.retry_count ? ` (${r.retry_count} retries)` : ""}` },
  { id: "detail", header: "Errors and warnings", width: 420, cell: (r) => r.error_message ? <span className="text-xs text-crit"><span className="font-mono">{r.error_class}</span>: {r.error_message}</span> : r.warnings?.length ? <span className="text-xs text-warn">Warning: {r.warnings.join("; ")}</span> : <span className="text-fg-subtle">—</span> },
];

function CollectionLog({ instances }: { instances: any[] }) {
  const nav = useNavigate();
  return (
    <DataTable<Run> tableId="collection-runs" endpoint="/runs" rowKey={(r) => r.id} columns={runColumns} defaultSort="-started_at" exportName={false}
      onRowClick={(r) => nav(`/admin/integrations/runs/${r.id}`)} refetchInterval={30_000}
      filters={[
        { key: "instance_id", label: "Instance", type: "select", options: instances.map((i) => ({ value: i.id, label: i.name })) },
        { key: "status", label: "Result", type: "select", options: ["success", "partial", "failed", "abandoned", "unsupported", "running"].map((s) => ({ value: s, label: s })) },
        { key: "category", label: "Category", type: "text", placeholder: "Exact category key" },
      ]}
      quickFilters={[{ id: "failed", label: "Failed attempts", filters: { status: "failed,abandoned" } }, { id: "partial", label: "Incomplete", filters: { status: "partial" } }, { id: "ok", label: "Successful", filters: { status: "success" } }]}
      emptyTitle="No collections have run yet" emptyBody="Runs appear here once the scheduler dispatches a collection or one is triggered manually." />
  );
}

function CapabilityMatrix() {
  const q = useQuery<any[]>({ queryKey: ["/capability-matrix"], queryFn: () => api.get("/capability-matrix") });
  return (
    <div className="space-y-3">
      <Card>
        <CardHeader title="Status vocabulary" description="An unsupported or unlicensed capability is never reported as healthy; dependent checks show as not applicable." />
        <dl className="grid gap-x-6 gap-y-1.5 p-3.5 text-sm sm:grid-cols-2">
          {Object.entries(CAPABILITY).filter(([k]) => k !== "unknown").map(([k, c]) => <div key={k} className="flex gap-2"><dt className="w-52 shrink-0"><OpStatus status={c.status} label={c.label} /></dt><dd className="text-fg-muted text-xs">{c.help}</dd></div>)}
        </dl>
      </Card>
      <QueryBody q={q}>{() => q.data!.map((t) => (
        <Card key={t.type_key}>
          <CardHeader title={t.display_name} actions={t.live_validated ? <Badge tone="accent">live-validated</Badge> : <Badge tone="outline">not live-validated</Badge>}
            description={t.docs_verified ? `Documentation basis: ${t.docs_verified}` : "Documentation basis not recorded"} />
          <SimpleTable<any> rows={t.capabilities} rowKey={(c) => c.key} empty="This connector declares no capabilities."
            cols={[
              { header: "Capability", cell: (c) => <span className="font-medium">{c.label}</span>, className: "w-[26%]" },
              { header: "Documented support", cell: (c) => <OpStatus status={CAPABILITY[c.status]?.status ?? "unknown"} label={CAPABILITY[c.status]?.label ?? c.status} />, className: "w-[18%]" },
              { header: "Note", cell: (c) => <span className="text-xs text-fg-muted">{c.note || "—"}</span> },
              { header: "Discovered per instance", cell: (c) => c.instances?.length ? c.instances.map((i: any) => <span key={i.instance} className="block text-xs">{i.instance}: {CAPABILITY[i.status]?.label ?? i.status}</span>) : <span className="text-xs text-fg-subtle">run “Test connection” to discover</span> },
            ]} />
        </Card>
      ))}</QueryBody>
    </div>
  );
}

