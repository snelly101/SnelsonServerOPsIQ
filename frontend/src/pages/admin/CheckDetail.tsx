import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/empty-state";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Badge, Card, CardHeader, JsonView, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { MaintenanceBadge, StatusBadge } from "@/components/ui/status";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatDateTime, titleCase } from "@/lib/utils";
import { OPERATORS, thresholdText, VALUE_TYPES } from "./Checks";
import { ConfirmDialog, ReadOnlyNote, SimpleTable, TagInput, Toggle, useAct } from "./shared";

const COND_OPS: Record<string, string> = { eq: "equals", ne: "does not equal", in: "is one of", not_in: "is not one of", exists: "is present", not_exists: "is absent", contains: "contains", matches: "matches pattern", gt: ">", gte: "≥", lt: "<", lte: "≤", within_days: "is within the last (days)", older_than_days: "is older than (days)" };
export const SCOPE_LABELS: Record<string, string> = { asset: "Individual asset", asset_group: "Asset group", asset_type: "Asset type", instance: "Integration instance", integration: "Integration type", organisation: "Entire organisation", definition: "Check definition (default)" };

/** "true" -> true, "12" -> 12, otherwise the string: lets admins enter JSON scalars in plain inputs. */
export function parseScalar(s: string): unknown {
  const t = s.trim();
  if (t === "true") return true;
  if (t === "false") return false;
  if (t === "null") return null;
  if (t !== "" && !isNaN(Number(t))) return Number(t);
  return t;
}
const show = (v: unknown) => (v === null || v === undefined ? "" : Array.isArray(v) ? v.map(String).join(", ") : String(v));
const parseThreshold = (s: string, vt: string) => (s.trim() === "" ? null : vt === "version" ? s.trim() : Number(s));

function Conditions({ value, onChange, disabled }: { value: any[]; onChange: (v: any[]) => void; disabled?: boolean }) {
  const set = (i: number, patch: any) => onChange(value.map((c, j) => (j === i ? { ...c, ...patch } : c)));
  return (
    <div className="space-y-1.5">
      {value.length === 0 && <p className="text-xs text-fg-subtle">No conditions — the check applies to every record of this kind.</p>}
      {value.map((c, i) => {
        const multi = c.op === "in" || c.op === "not_in";
        const none = c.op === "exists" || c.op === "not_exists";
        return (
          <div key={i} className="flex items-center gap-1.5">
            <span className="w-9 text-2xs text-fg-subtle uppercase">{i ? "and" : "when"}</span>
            <Input aria-label="Attribute" className="font-mono flex-1" placeholder="attribute" disabled={disabled} value={c.field ?? ""} onChange={(e) => set(i, { field: e.target.value })} />
            <Select aria-label="Operator" className="w-40" disabled={disabled} value={c.op ?? "eq"} onChange={(e) => set(i, { op: e.target.value })}>{Object.entries(COND_OPS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>
            {!none && <Input aria-label="Value" className="flex-1" placeholder={multi ? "a, b, c" : "value"} disabled={disabled} defaultValue={show(c.value)}
              onBlur={(e) => set(i, { value: multi ? e.target.value.split(",").map((x) => parseScalar(x)).filter((x) => x !== "") : parseScalar(e.target.value) })} />}
            {!disabled && <Button size="icon" variant="ghost" aria-label="Remove condition" onClick={() => onChange(value.filter((_, j) => j !== i))}><Trash2 /></Button>}
          </div>
        );
      })}
      {!disabled && <Button size="sm" onClick={() => onChange([...value, { field: "", op: "eq", value: "" }])}><Plus />Add condition</Button>}
    </div>
  );
}

export function CheckDetail() {
  const { id } = useParams();
  const { can } = useAuth();
  const edit = can("policies.write");
  const q = useQuery<any>({ queryKey: ["/checks", id], queryFn: () => api.get(`/checks/${id}`) });
  const meta = useMeta();
  const [f, setF] = useState<any>(null);
  const [policy, setPolicy] = useState<any>(null);
  const [delPol, setDelPol] = useState<any>(null);
  const act = useAct();
  const c = q.data;
  useEffect(() => {
    if (c) setF({ name: c.name, description: c.description, group_label: c.group_label, spec: c.spec ?? {}, warning: show(c.warning), critical: show(c.critical), applicability: c.applicability ?? [], freshness_minutes: c.freshness_minutes, remediation: c.remediation, enabled: c.enabled, maintenance_behaviour: c.maintenance_behaviour });
  }, [c?.id, c?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  if (q.isLoading || (c && !f)) return <div className="space-y-3"><Skeleton className="h-10 w-72" /><Skeleton className="h-80" /></div>;
  if (q.isError) return <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>;
  const vt = f.spec.value_type ?? "number";
  const isThreshold = c.evaluator === "threshold", isState = c.evaluator === "state";
  const setSpec = (patch: any) => setF({ ...f, spec: { ...f.spec, ...patch } });
  const numBad = (s: string) => vt !== "version" && s.trim() !== "" && isNaN(Number(s));
  const invalid = !f.name.trim() || (isThreshold && (numBad(f.warning) || numBad(f.critical))) || (c.evaluator !== "coverage" && !String(f.spec.field ?? "").trim());
  const save = () => act.run(() => api.patch(`/checks/${id}`, {
    name: f.name, description: f.description, group_label: f.group_label, spec: f.spec, applicability: f.applicability.filter((x: any) => x.field),
    freshness_minutes: Number(f.freshness_minutes), remediation: f.remediation, enabled: f.enabled, maintenance_behaviour: f.maintenance_behaviour,
    ...(isThreshold ? { warning: parseThreshold(f.warning, vt), critical: parseThreshold(f.critical, vt) } : {}),
  }), `Saved as version ${c.version + 1}. Earlier results and reports keep the thresholds that applied at the time.`, ["/checks"]);
  const typeName = (meta.data?.integration_types ?? []).find((t: any) => t.type_key === c.integration_type)?.display_name ?? c.integration_type;
  return (
    <>
      <PageHeader title={c.name}
        description={<><code className="font-mono text-xs">{c.key}</code> · {typeName} · version {c.version}{c.built_in ? " · shipped with the connector" : " · custom"} · <Link className="text-accent hover:underline" to="/admin/checks">Check Library</Link></>}
        actions={<><Link className="text-sm text-accent hover:underline" to={`/issues?check_id=${c.id}`}>Open issues from this check</Link>{edit && <Button variant="primary" loading={act.busy} disabled={invalid} onClick={save}>Save as new version</Button>}</>} />
      {!edit && <ReadOnlyNote permission="policies.write" what="this check" />}
      <Tabs defaultValue="definition">
        <TabsList><TabsTrigger value="definition">Definition</TabsTrigger><TabsTrigger value="policies">Scoped overrides ({c.policies.length})</TabsTrigger><TabsTrigger value="results">Current results ({c.states.length})</TabsTrigger><TabsTrigger value="versions">Version history ({c.versions.length})</TabsTrigger></TabsList>
        <TabsContent value="definition">
          <div className="grid gap-3 xl:grid-cols-2">
            <Card>
              <CardHeader title="What is evaluated" />
              <div className="p-3.5 space-y-3">
                <Field label="Name" required>{(i) => <Input id={i} disabled={!edit} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />}</Field>
                <Field label="Description">{(i) => <Textarea id={i} disabled={!edit} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />}</Field>
                <div className="grid grid-cols-2 gap-3">
                  <Field label="Group on Daily Checks">{(i) => <Input id={i} disabled={!edit} value={f.group_label} onChange={(e) => setF({ ...f, group_label: e.target.value })} />}</Field>
                  <Field label="Data freshness requirement (minutes)" hint="Older data makes the result stale, never healthy">{(i) => <Input id={i} type="number" min={5} max={43200} disabled={!edit} value={f.freshness_minutes} onChange={(e) => setF({ ...f, freshness_minutes: e.target.value })} />}</Field>
                </div>
                <dl className="grid grid-cols-3 gap-2 text-xs rounded border border-border bg-muted/40 p-2.5">
                  <div><dt className="text-fg-subtle">Data category</dt><dd className="font-mono">{c.category}</dd></div>
                  <div><dt className="text-fg-subtle">Record kind</dt><dd className="font-mono">{c.record_kind}</dd></div>
                  <div><dt className="text-fg-subtle">Depends on capability</dt><dd className="font-mono">{c.capability_key ?? "—"}</dd></div>
                </dl>
                <div><h3 className="label mb-1.5">Applicability rules</h3><Conditions disabled={!edit} value={f.applicability} onChange={(v) => setF({ ...f, applicability: v })} /></div>
                <Toggle label="Enabled" disabled={!edit} checked={f.enabled} onChange={(v) => setF({ ...f, enabled: v })} hint="A disabled check is not evaluated and reports nothing." />
                <Toggle label="Suppress notifications during maintenance windows" disabled={!edit} checked={f.maintenance_behaviour !== "none"} onChange={(v) => setF({ ...f, maintenance_behaviour: v ? "suppress_notifications" : "none" })} hint="The technical result is always shown; only notifications are affected." />
              </div>
            </Card>
            <div className="space-y-3">
              <Card>
                <CardHeader title={isThreshold ? "Thresholds" : isState ? "State mapping" : "Coverage requirement"} description={isThreshold ? "A breach of the critical threshold takes precedence over warning. Leave a threshold blank to not use that level." : isState ? "A value in none of the lists evaluates to unknown — never healthy." : "Assets from one platform must also be present in another, on the same canonical asset."} />
                <div className="p-3.5 space-y-3">
                  {c.evaluator !== "coverage" && <Field label="Attribute" required>{(i) => <Input id={i} className="font-mono" disabled={!edit} value={f.spec.field ?? ""} onChange={(e) => setSpec({ field: e.target.value })} />}</Field>}
                  {isThreshold && (<>
                    <div className="grid grid-cols-2 gap-3">
                      <Field label="Value is a">{(i) => <Select id={i} disabled={!edit} value={vt} onChange={(e) => setSpec({ value_type: e.target.value })}>{Object.entries(VALUE_TYPES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
                      <Field label="Breach when the value">{(i) => <Select id={i} disabled={!edit} value={f.spec.operator ?? "lt"} onChange={(e) => setSpec({ operator: e.target.value })}>{Object.entries(OPERATORS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
                      <Field label="Warning threshold" error={numBad(f.warning) ? "Must be a number" : undefined}>{(i) => <Input id={i} disabled={!edit} placeholder="not used" value={f.warning} onChange={(e) => setF({ ...f, warning: e.target.value })} />}</Field>
                      <Field label="Critical threshold" error={numBad(f.critical) ? "Must be a number" : undefined}>{(i) => <Input id={i} disabled={!edit} placeholder="not used" value={f.critical} onChange={(e) => setF({ ...f, critical: e.target.value })} />}</Field>
                    </div>
                    <Field label="Display unit">{(i) => <Input id={i} className="w-28" disabled={!edit} value={f.spec.unit ?? ""} onChange={(e) => setSpec({ unit: e.target.value })} />}</Field>
                  </>)}
                  {isState && ["healthy", "warning", "critical"].map((lvl) => (
                    <Field key={lvl} label={`${titleCase(lvl)} when the value is`} hint="Press Enter after each value; true / false and numbers are recognised">{(i) =>
                      <TagInput id={i} disabled={!edit} value={(f.spec[lvl] ?? []).map(String)} onChange={(v) => setSpec({ [lvl]: v.map(parseScalar) })} />}</Field>
                  ))}
                  {c.evaluator === "coverage" && <JsonView value={c.spec} />}
                  {c.evaluator !== "coverage" && (
                    <Field label="When the source does not provide the attribute">{(i) => <Select id={i} disabled={!edit} value={f.spec.missing ?? "unknown"} onChange={(e) => setSpec({ missing: e.target.value })}><option value="unknown">Result is unknown (default)</option><option value="not_applicable">Check does not apply to that record</option></Select>}</Field>
                  )}
                  <p className="rounded border border-border bg-muted/40 px-2.5 py-1.5 text-xs"><span className="text-fg-subtle">In words: </span>{thresholdText({ ...c, spec: f.spec, warning: isThreshold ? parseThreshold(f.warning, vt) : c.warning, critical: isThreshold ? parseThreshold(f.critical, vt) : c.critical })}</p>
                </div>
              </Card>
              <Card><CardHeader title="Remediation guidance" description="Shown to engineers on issues raised by this check." /><div className="p-3.5"><Textarea aria-label="Remediation guidance" className="min-h-[96px]" disabled={!edit} value={f.remediation} onChange={(e) => setF({ ...f, remediation: e.target.value })} /></div></Card>
            </div>
          </div>
        </TabsContent>
        <TabsContent value="policies">
          <Card className="mb-3">
            <CardHeader title="Threshold precedence" description="The most specific matching override wins. Without any override the definition's own thresholds apply." />
            <ol className="flex flex-wrap items-center gap-1.5 px-3.5 py-2.5 text-xs">
              {c.precedence.map((s: string, i: number) => <li key={s} className="inline-flex items-center gap-1.5"><Badge tone={c.policies.some((p: any) => p.scope_type === s) ? "accent" : "outline"}>{i + 1}. {SCOPE_LABELS[s] ?? s}</Badge>{i < c.precedence.length - 1 && <ArrowRight className="size-3 text-fg-subtle" aria-hidden />}</li>)}
            </ol>
          </Card>
          <Card>
            <CardHeader title="Scoped overrides" actions={edit && c.evaluator !== "coverage" && <Button size="sm" onClick={() => setPolicy({ scope_type: "organisation", scope_ref: "", warning: show(c.warning), critical: show(c.critical), enabled: true, reason: "" })}><Plus />Add override</Button>} />
            <SimpleTable<any> rows={c.policies} rowKey={(p) => p.id} empty="No overrides. The definition's thresholds apply everywhere."
              cols={[
                { header: "Scope", cell: (p) => <><span className="font-medium">{SCOPE_LABELS[p.scope_type] ?? p.scope_type}</span>{p.scope_ref && <span className="block text-xs font-mono text-fg-muted break-all">{p.scope_ref}</span>}</> },
                { header: "Effect", cell: (p) => p.enabled ? <span className="text-xs">warning {show(p.warning) || "—"} · critical {show(p.critical) || "—"}</span> : <Badge>check not applied in this scope</Badge> },
                { header: "Reason", cell: (p) => <span className="text-xs text-fg-muted">{p.reason || "—"}</span> },
                { header: "Set by", cell: (p) => <span className="text-xs">{p.created_by} · {formatDateTime(p.created_at)}</span> },
                { header: "", align: "right", cell: (p) => edit && <span className="inline-flex gap-1"><Button size="sm" onClick={() => setPolicy({ ...p, warning: show(p.warning), critical: show(p.critical) })}>Edit</Button><Button size="icon" variant="ghost" aria-label="Remove override" onClick={() => setDelPol(p)}><Trash2 /></Button></span> },
              ]} />
          </Card>
        </TabsContent>
        <TabsContent value="results">
          <Card>
            <SimpleTable<any> rows={c.states} rowKey={(s) => s.instance_id} empty="This check has not been evaluated for any integration instance yet."
              cols={[
                { header: "Instance", cell: (s) => <Link className="font-medium hover:underline" to={`/admin/integrations/${s.instance_id}`}>{s.instance_name}</Link> },
                { header: "Result", cell: (s) => <span className="inline-flex items-center gap-1.5"><StatusBadge state={s.state} />{s.in_maintenance && <MaintenanceBadge />}</span> },
                { header: "Previous", cell: (s) => s.previous_state ? <StatusBadge state={s.previous_state} compact /> : "—" },
                { header: "Affected / assessed", align: "right", cell: (s) => `${s.affected_count} / ${s.assessed_count}` },
                { header: "Excluded", align: "right", cell: (s) => s.excluded_count }, { header: "Unknown", align: "right", cell: (s) => s.unknown_count },
                { header: "Evaluated", cell: (s) => <RelativeTime value={s.evaluated_at} /> }, { header: "Last valid evaluation", cell: (s) => <RelativeTime value={s.last_valid_at} /> },
                { header: "Explanation", cell: (s) => <span className="text-xs text-fg-muted">{s.evidence?.explanation || "—"}</span> },
              ]} />
          </Card>
        </TabsContent>
        <TabsContent value="versions">
          <Card>
            <CardHeader title="Version history" description="An immutable snapshot of the definition and its overrides is kept for every version. Historical results reference the version that produced them." />
            <ul className="divide-y">
              {c.versions.map((v: any) => (
                <li key={v.version} className="px-3.5 py-2.5">
                  <details>
                    <summary className="cursor-pointer text-sm flex flex-wrap gap-x-3"><span className="font-medium">Version {v.version}{v.version === c.version && " (current)"}</span><span className="text-fg-muted">{v.actor} · {formatDateTime(v.created_at)}</span><span className="text-xs text-fg-subtle">{thresholdText({ evaluator: v.snapshot.evaluator, spec: v.snapshot.spec, warning: v.snapshot.warning, critical: v.snapshot.critical })}{v.snapshot.enabled === false && " · disabled"} · {v.snapshot.policies?.length ?? 0} override(s)</span></summary>
                    <JsonView value={v.snapshot} className="mt-2" />
                  </details>
                </li>
              ))}
            </ul>
          </Card>
        </TabsContent>
      </Tabs>
      {policy && <PolicyDialog checkId={id!} check={c} initial={policy} onClose={() => setPolicy(null)} />}
      <ConfirmDialog open={!!delPol} onOpenChange={() => setDelPol(null)} title="Remove override?" danger confirmLabel="Remove" busy={act.busy}
        onConfirm={async () => { await act.run(() => api.del(`/checks/${id}/policies/${delPol.id}`), "Override removed (new version recorded)", ["/checks"]); setDelPol(null); }}>
        <p>The next less specific override, or the definition's thresholds, will apply to this scope from the next evaluation.</p>
      </ConfirmDialog>
    </>
  );
}

export function PolicyDialog({ checkId, check, initial, onClose }: { checkId: string; check: any; initial: any; onClose: () => void }) {
  const [p, setP] = useState(initial);
  const meta = useMeta();
  const inst = useQuery<any[]>({ queryKey: ["/integrations"], queryFn: () => api.get("/integrations") });
  const act = useAct();
  const vt = check.spec?.value_type ?? "number";
  const isThreshold = check.evaluator === "threshold";
  const save = async () => {
    const ok = await act.run(() => api.put(`/checks/${checkId}/policies`, {
      scope_type: p.scope_type, scope_ref: p.scope_type === "organisation" ? "" : p.scope_ref.trim(), enabled: p.enabled, reason: p.reason,
      warning: isThreshold ? parseThreshold(p.warning, vt) : null, critical: isThreshold ? parseThreshold(p.critical, vt) : null,
    }), "Override saved (new check version recorded)", ["/checks"]);
    if (ok) onClose();
  };
  const refOptions: { value: string; label: string }[] | null =
    p.scope_type === "integration" ? [{ value: check.integration_type, label: check.integration_type }]
      : p.scope_type === "instance" ? (inst.data ?? []).filter((i) => i.type_key === check.integration_type).map((i) => ({ value: i.id, label: i.name }))
        : p.scope_type === "asset_type" ? (meta.data?.asset_types ?? []).map((t: string) => ({ value: t, label: titleCase(t) })) : null;
  return (
    <Dialog open onOpenChange={onClose} title={initial.id ? "Edit override" : "Add scoped override"} description={`For “${check.name}”. More specific scopes take precedence over broader ones.`}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={p.scope_type !== "organisation" && !p.scope_ref.trim()} onClick={save}>Save override</Button></>}>
      <div className="space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Scope" required>{(i) => <Select id={i} disabled={!!initial.id} value={p.scope_type} onChange={(e) => setP({ ...p, scope_type: e.target.value, scope_ref: "" })}>{(meta.data?.policy_scopes ?? []).map((s: string) => <option key={s} value={s}>{SCOPE_LABELS[s] ?? s}</option>)}</Select>}</Field>
          {p.scope_type !== "organisation" && (
            <Field label="Applies to" required hint={p.scope_type === "asset" ? "S.A.M. asset ID (from the asset page URL)" : p.scope_type === "asset_group" ? "Asset group label" : undefined}>{(i) => refOptions
              ? <Select id={i} disabled={!!initial.id} value={p.scope_ref} onChange={(e) => setP({ ...p, scope_ref: e.target.value })}><option value="">Select…</option>{refOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</Select>
              : <Input id={i} disabled={!!initial.id} className="font-mono" value={p.scope_ref} onChange={(e) => setP({ ...p, scope_ref: e.target.value })} />}</Field>
          )}
        </div>
        <Toggle label="Apply this check in this scope" checked={p.enabled} onChange={(v) => setP({ ...p, enabled: v })} hint="Turn off to make the check not applicable here (counted as excluded, and visible in assurance)." />
        {isThreshold && p.enabled && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Warning threshold" hint={`definition: ${show(check.warning) || "not used"}`}>{(i) => <Input id={i} value={p.warning} placeholder="not used" onChange={(e) => setP({ ...p, warning: e.target.value })} />}</Field>
            <Field label="Critical threshold" hint={`definition: ${show(check.critical) || "not used"}`}>{(i) => <Input id={i} value={p.critical} placeholder="not used" onChange={(e) => setP({ ...p, critical: e.target.value })} />}</Field>
          </div>
        )}
        <Field label="Reason" hint="Recorded with the override and in the audit log">{(i) => <Textarea id={i} value={p.reason} onChange={(e) => setP({ ...p, reason: e.target.value })} />}</Field>
      </div>
    </Dialog>
  );
}
