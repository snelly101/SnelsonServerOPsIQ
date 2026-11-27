import { useQueries, useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader, RelativeTime } from "@/components/ui/misc";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatDateTime, titleCase } from "@/lib/utils";
import { SCOPE_LABELS } from "./CheckDetail";
import { thresholdText } from "./Checks";
import { ChipSelect, ConfirmDialog, fromLocalInput, OpStatus, QueryBody, ReadOnlyNote, SimpleTable, useAct } from "./shared";

export function Policies() {
  const { can, me } = useAuth();
  const edit = can("policies.write");
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") ?? "overrides";
  const checks = useQuery<any[]>({ queryKey: ["/checks"], queryFn: () => api.get("/checks") });
  const withPol = (checks.data ?? []).filter((c) => c.policy_count > 0);
  const details = useQueries({ queries: withPol.map((c) => ({ queryKey: ["/checks", c.id], queryFn: () => api.get<any>(`/checks/${c.id}`) })) });
  const overrides = details.flatMap((d) => (d.data ? d.data.policies.map((p: any) => ({ ...p, check: d.data })) : []));
  const inst = useQuery<any[]>({ queryKey: ["/integrations"], queryFn: () => api.get("/integrations") });
  const instName = (id: string) => inst.data?.find((i) => i.id === id)?.name ?? id;
  const [showEnded, setShowEnded] = useState(false);
  const excl = useQuery<any[]>({ queryKey: ["/exclusions", showEnded], queryFn: () => api.get("/exclusions", showEnded ? {} : { active: true }) });
  const [add, setAdd] = useState(false);
  const [end, setEnd] = useState<any>(null);
  const act = useAct();
  return (
    <>
      <PageHeader title="Thresholds & Policies" description="Where the organisation's policy differs from a check's defaults: scoped threshold overrides, and exclusions for systems that legitimately do not need a check. Both stay visible in assurance reporting." />
      {!edit && <ReadOnlyNote permission="policies.write" what="policies and exclusions" />}
      <Tabs value={tab} onValueChange={(v) => setSp(v === "overrides" ? {} : { tab: v }, { replace: true })}>
        <TabsList><TabsTrigger value="overrides">Threshold overrides ({checks.data ? withPol.reduce((n, c) => n + c.policy_count, 0) : "…"})</TabsTrigger><TabsTrigger value="exclusions">Exclusions ({excl.data?.filter((e) => e.active && !e.expired).length ?? "…"})</TabsTrigger></TabsList>
        <TabsContent value="overrides">
          <Card>
            <CardHeader title="All scoped overrides" description="Precedence, most specific first: asset → asset group → asset type → integration instance → integration type → organisation → check definition. Add or edit overrides on a check's page." />
            <QueryBody q={checks}>{() => (
              <SimpleTable<any> rows={overrides} rowKey={(p) => p.id}
                empty={details.some((d) => d.isLoading) ? "Loading overrides…" : <>No overrides exist — every check uses its definition's thresholds. Open a check in the <Link className="text-accent hover:underline" to="/admin/checks">Check Library</Link> to add one.</>}
                cols={[
                  { header: "Check", cell: (p) => <Link className="font-medium hover:underline" to={`/admin/checks/${p.check.id}`}>{p.check.name}</Link> },
                  { header: "Scope", cell: (p) => <><Badge tone="accent">{SCOPE_LABELS[p.scope_type] ?? p.scope_type}</Badge>{p.scope_ref && <span className="ml-1.5 text-xs text-fg-muted">{p.scope_type === "instance" ? instName(p.scope_ref) : p.scope_ref}</span>}</> },
                  { header: "Override", cell: (p) => p.enabled ? <span className="text-xs">warning {String(p.warning ?? "—")} · critical {String(p.critical ?? "—")}</span> : <Badge>not applied in scope</Badge> },
                  { header: "Definition default", cell: (p) => <span className="text-xs text-fg-muted">{thresholdText(p.check)}</span> },
                  { header: "Reason", cell: (p) => <span className="text-xs text-fg-muted">{p.reason || "—"}</span> },
                  { header: "Set by", cell: (p) => <span className="text-xs">{p.created_by} · {formatDateTime(p.created_at)}</span> },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
        <TabsContent value="exclusions">
          <Card>
            <CardHeader title="Exclusions" description="Every exclusion needs a reason and an owner. Ending an exclusion keeps its record for audit; it is never deleted."
              actions={<><label className="flex items-center gap-1.5 text-xs text-fg-muted"><input type="checkbox" checked={showEnded} onChange={(e) => setShowEnded(e.target.checked)} />Show ended</label>{edit && <Button size="sm" onClick={() => setAdd(true)}><Plus />Add exclusion</Button>}</>} />
            <QueryBody q={excl}>{() => (
              <SimpleTable<any> rows={excl.data!} rowKey={(e) => e.id} empty="No exclusions are active. Every applicable record is being evaluated."
                cols={[
                  { header: "Target", cell: (e) => e.asset_id ? <Link className="font-medium hover:underline" to={`/assets/${e.asset_id}`}>{e.target_name ?? e.asset_id}</Link> : e.source_record_id ? <Link className="font-medium hover:underline" to={`/records/${e.source_record_id}`}>{e.target_name}</Link> : <><code className="font-mono text-xs">{e.name_pattern}</code><span className="block text-xs text-fg-subtle">name pattern{e.record_kind && ` · ${e.record_kind}`}{e.instance_id && ` · ${instName(e.instance_id)}`}</span></> },
                  { header: "Kind", cell: (e) => titleCase(e.kind) },
                  { header: "Applies to checks", cell: (e) => e.check_keys?.length ? <span className="text-xs font-mono">{e.check_keys.join(", ")}</span> : <span className="text-xs text-fg-muted">those implied by the kind</span> },
                  { header: "Reason", cell: (e) => <span className="text-xs">{e.reason}</span> }, { header: "Owner", cell: (e) => e.owner_name },
                  { header: "Expires", cell: (e) => e.expires_at ? <RelativeTime value={e.expires_at} /> : <span className="text-fg-subtle">no expiry</span> },
                  { header: "Status", cell: (e) => !e.active ? <OpStatus status="unknown" label="Ended" /> : e.expired ? <OpStatus status="warning" label="Expired" /> : <OpStatus status="ok" label="Active" /> },
                  { header: "", align: "right", cell: (e) => edit && e.active && <Button size="sm" onClick={() => setEnd(e)}>End</Button> },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
      </Tabs>
      {add && <AddExclusion owner={me.display_name} instances={inst.data ?? []} checks={checks.data ?? []} onClose={() => setAdd(false)} />}
      <ConfirmDialog open={!!end} onOpenChange={() => setEnd(null)} title="End this exclusion?" confirmLabel="End exclusion" busy={act.busy}
        onConfirm={async () => { await act.run(() => api.del(`/exclusions/${end.id}`), "Exclusion ended", ["/exclusions"]); setEnd(null); }}>
        <p>“{end?.target_name ?? end?.name_pattern}” will be evaluated again from the next collection, and may raise issues.</p>
      </ConfirmDialog>
    </>
  );
}

function AddExclusion({ owner, instances, checks, onClose }: { owner: string; instances: any[]; checks: any[]; onClose: () => void }) {
  const meta = useMeta();
  const [mode, setMode] = useState<"asset" | "pattern">("asset");
  const [f, setF] = useState({ kind: "retired", reason: "", owner_name: owner, expires: "", name_pattern: "", instance_id: "", record_kind: "", check_keys: [] as string[] });
  const [term, setTerm] = useState("");
  const [asset, setAsset] = useState<any>(null);
  const search = useQuery<any>({ queryKey: ["/assets", "pick", term], queryFn: () => api.get("/assets", { q: term, page_size: 8 }), enabled: term.trim().length >= 2 && !asset });
  const act = useAct();
  const valid = f.reason.trim().length >= 3 && f.owner_name.trim() && (mode === "asset" ? !!asset : !!f.name_pattern.trim());
  const save = async () => {
    const ok = await act.run(() => api.post("/exclusions", {
      kind: f.kind, reason: f.reason.trim(), owner_name: f.owner_name.trim(), expires_at: fromLocalInput(f.expires), check_keys: f.check_keys,
      ...(mode === "asset" ? { asset_id: asset.id } : { name_pattern: f.name_pattern.trim(), instance_id: f.instance_id || null, record_kind: f.record_kind || null }),
    }), "Exclusion created. It takes effect at the next evaluation and is visible in assurance reporting.", ["/exclusions"]);
    if (ok) onClose();
  };
  return (
    <Dialog open onOpenChange={onClose} size="lg" title="Add exclusion" description="Excluded records are counted as excluded — not as healthy — and listed in assurance evidence."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!valid} onClick={save}>Create exclusion</Button></>}>
      <div className="space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Kind" required>{(i) => <Select id={i} value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>{(meta.data?.exclusion_kinds ?? []).map((k: string) => <option key={k} value={k}>{titleCase(k)}</option>)}</Select>}</Field>
          <Field label="Target by" required>{(i) => <Select id={i} value={mode} onChange={(e) => setMode(e.target.value as any)}><option value="asset">A specific asset</option><option value="pattern">Record name pattern</option></Select>}</Field>
        </div>
        {mode === "asset" ? (
          <Field label="Asset" required hint="Search by hostname or serial number">{(i) => asset ? (
            <div className="flex items-center justify-between rounded border border-border px-2.5 h-8 text-sm"><span>{asset.display_name} <span className="text-fg-subtle text-xs">{titleCase(asset.asset_type)} · {asset.ref}</span></span><button type="button" className="text-xs text-accent hover:underline" onClick={() => setAsset(null)}>Change</button></div>
          ) : (
            <div>
              <Input id={i} value={term} onChange={(e) => setTerm(e.target.value)} placeholder="Type at least 2 characters" autoComplete="off" />
              {term.trim().length >= 2 && (
                <ul className="mt-1 rounded border border-border max-h-44 overflow-auto text-sm" aria-label="Matching assets">
                  {search.isLoading ? <li className="px-2.5 py-1.5 text-fg-subtle">Searching…</li> : (search.data?.items ?? []).length === 0 ? <li className="px-2.5 py-1.5 text-fg-subtle">No assets match.</li>
                    : search.data.items.map((a: any) => <li key={a.id}><button type="button" className="w-full text-left px-2.5 py-1.5 hover:bg-muted" onClick={() => setAsset(a)}>{a.display_name} <span className="text-fg-subtle text-xs">{titleCase(a.asset_type)} · {a.ref}</span></button></li>)}
                </ul>
              )}
            </div>
          )}</Field>
        ) : (
          <div className="grid grid-cols-3 gap-3">
            <Field label="Name pattern" required hint="Wildcards: * and ?  e.g. TEST-*">{(i) => <Input id={i} className="font-mono" value={f.name_pattern} onChange={(e) => setF({ ...f, name_pattern: e.target.value })} />}</Field>
            <Field label="Limit to instance">{(i) => <Select id={i} value={f.instance_id} onChange={(e) => setF({ ...f, instance_id: e.target.value })}><option value="">Any instance</option>{instances.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</Select>}</Field>
            <Field label="Limit to record kind" hint="e.g. vm, interface, ipsec_tunnel">{(i) => <Input id={i} className="font-mono" value={f.record_kind} onChange={(e) => setF({ ...f, record_kind: e.target.value })} />}</Field>
          </div>
        )}
        <Field label="Limit to specific checks" hint="Optional. With none selected, the kind decides: retired / test system / specialist / other exclude from every check; the remaining kinds only from related checks.">{() => (
          <details><summary className="cursor-pointer text-xs text-accent">{f.check_keys.length ? `${f.check_keys.length} selected` : "Choose checks"}</summary>
            <div className="mt-2 max-h-40 overflow-auto"><ChipSelect label="Checks" options={checks.map((c) => ({ value: c.key, label: c.name }))} value={f.check_keys} onChange={(v) => setF({ ...f, check_keys: v })} /></div>
          </details>)}</Field>
        <Field label="Reason" required>{(i) => <Textarea id={i} value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} />}</Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Owner" required>{(i) => <Input id={i} value={f.owner_name} onChange={(e) => setF({ ...f, owner_name: e.target.value })} />}</Field>
          <Field label="Expiry" hint="Optional — the exclusion stops applying after this time">{(i) => <Input id={i} type="datetime-local" value={f.expires} onChange={(e) => setF({ ...f, expires: e.target.value })} />}</Field>
        </div>
      </div>
    </Dialog>
  );
}
