import { useQuery } from "@tanstack/react-query";
import { Plus, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader } from "@/components/ui/misc";
import { StateCount } from "@/components/ui/status";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { QueryBody, ReadOnlyNote, SimpleTable, Toggle, useAct } from "./shared";

export const OPERATORS: Record<string, string> = { lt: "is below", lte: "is at or below", gt: "is above", gte: "is at or above" };
export const VALUE_TYPES: Record<string, string> = { number: "Number", age_minutes: "Age of timestamp (minutes)", age_days: "Age of timestamp (days)", days_until: "Days until timestamp", version: "Version" };

export function thresholdText(c: any): string {
  if (c.evaluator === "coverage") return `must also exist in ${c.spec?.required_type ?? "?"}`;
  if (c.evaluator === "state") return `${c.spec?.field}: ${["critical", "warning"].filter((k) => c.spec?.[k]?.length).map((k) => `${k} when ${c.spec[k].map(String).join(" / ")}`).join("; ") || "state mapping"}`;
  const unit = c.spec?.unit ?? { age_minutes: " min", age_days: " d", days_until: " d" }[c.spec?.value_type as string] ?? "";
  const part = (label: string, v: unknown) => (v === null || v === undefined ? null : `${label} ${OPERATORS[c.spec?.operator ?? "lt"]} ${v}${unit}`);
  return [part("warning", c.warning), part("critical", c.critical)].filter(Boolean).join(" · ") || "no threshold configured (not applicable until set)";
}

export function Checks() {
  const { can } = useAuth();
  const edit = can("policies.write");
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const type = sp.get("integration_type") ?? "";
  const [search, setSearch] = useState("");
  const [create, setCreate] = useState(false);
  const q = useQuery<any[]>({ queryKey: ["/checks"], queryFn: () => api.get("/checks") });
  const meta = useMeta();
  const types: any[] = meta.data?.integration_types ?? [];
  const names: Record<string, string> = Object.fromEntries(types.map((t) => [t.type_key, t.display_name]));
  const act = useAct();
  const groups = useMemo(() => {
    const term = search.trim().toLowerCase();
    const out = new Map<string, any[]>();
    for (const c of q.data ?? []) {
      if (type && c.integration_type !== type) continue;
      if (term && !`${c.name} ${c.key} ${c.group_label}`.toLowerCase().includes(term)) continue;
      out.set(c.integration_type, [...(out.get(c.integration_type) ?? []), c]);
    }
    return [...out.entries()].sort((a, b) => (names[a[0]] ?? a[0]).localeCompare(names[b[0]] ?? b[0]));
  }, [q.data, type, search, names]);
  const present = Array.from(new Set((q.data ?? []).map((c) => c.integration_type)));
  return (
    <>
      <PageHeader title="Check Library" description="Every health check is a configurable, versioned definition. Shipped thresholds are starting examples, not policy. Changing a check never rewrites historical results."
        actions={edit && <Button variant="primary" onClick={() => setCreate(true)}><Plus />Custom check</Button>} />
      {!edit && <ReadOnlyNote permission="policies.write" what="check definitions" />}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="relative"><Search className="absolute left-2 top-2 size-4 text-fg-subtle" aria-hidden /><Input aria-label="Search checks" className="pl-8 w-64" placeholder="Search checks" value={search} onChange={(e) => setSearch(e.target.value)} /></div>
        <Select aria-label="Integration" className="w-56" value={type} onChange={(e) => setSp(e.target.value ? { integration_type: e.target.value } : {}, { replace: true })}>
          <option value="">All integrations</option>
          {present.map((t) => <option key={t} value={t}>{names[t] ?? t}</option>)}
        </Select>
        {q.data && <span className="text-xs text-fg-muted">{q.data.length} definitions · {q.data.filter((c) => !c.enabled).length} disabled</span>}
      </div>
      <QueryBody q={q} rows={10}>{() => groups.length === 0 ? <Card><SimpleTable rows={[]} cols={[]} rowKey={() => 0} emptyVariant={q.data!.length ? "no-match" : "no-records"} empty={q.data!.length ? undefined : "No check definitions exist. They are seeded from the installed connectors at start-up."} /></Card> : (
        <div className="space-y-3">
          {groups.map(([t, list]) => (
            <Card key={t}>
              <CardHeader title={names[t] ?? t} description={`${list.length} check${list.length === 1 ? "" : "s"}`} />
              <SimpleTable<any> rows={list.sort((a, b) => a.group_label.localeCompare(b.group_label) || a.name.localeCompare(b.name))} rowKey={(c) => c.id} onRowClick={(c) => nav(`/admin/checks/${c.id}`)}
                cols={[
                  { header: "Check", className: "w-[30%]", cell: (c) => <><Link className={cn("font-medium hover:underline", !c.enabled && "text-fg-muted")} to={`/admin/checks/${c.id}`} onClick={(e) => e.stopPropagation()}>{c.name}</Link><span className="block text-xs text-fg-subtle">{c.group_label} · v{c.version}{!c.built_in && " · custom"}{c.spec?.origin === "native" && " · vendor alert"}</span></> },
                  { header: "Applies to", cell: (c) => <span className="text-xs text-fg-muted font-mono">{c.evaluator === "coverage" ? (c.spec?.population_asset_types ?? []).join(", ") : c.record_kind}</span> },
                  { header: "Rule", className: "w-[30%]", cell: (c) => <span className="text-xs">{thresholdText(c)}</span> },
                  { header: "Overrides", align: "right", cell: (c) => c.policy_count ? <Badge tone="accent">{c.policy_count}</Badge> : <span className="text-fg-subtle">—</span> },
                  { header: "Current results", cell: (c) => Object.keys(c.states ?? {}).length ? <span className="inline-flex gap-2.5">{["healthy", "warning", "critical", "unknown", "stale"].map((s) => <StateCount key={s} state={s} count={c.states[s] ?? 0} />)}</span> : <span className="text-xs text-fg-subtle">not evaluated</span> },
                  { header: "Enabled", cell: (c) => <span onClick={(e) => e.stopPropagation()}><Toggle label={c.enabled ? "On" : "Off"} disabled={!edit || act.busy} checked={c.enabled}
                    onChange={(v) => act.run(() => api.patch(`/checks/${c.id}`, { enabled: v }), `${c.name} ${v ? "enabled" : "disabled"} (new version recorded)`, ["/checks"])} /></span> },
                ]} />
            </Card>
          ))}
        </div>
      )}</QueryBody>
      {create && <CreateCheck types={types} onClose={() => setCreate(false)} onCreated={(id) => nav(`/admin/checks/${id}`)} />}
    </>
  );
}

function CreateCheck({ types, onClose, onCreated }: { types: any[]; onClose: () => void; onCreated: (id: string) => void }) {
  const [f, setF] = useState({ name: "", key: "", integration_type: types[0]?.type_key ?? "", category: "", record_kind: "", evaluator: "threshold", field: "" });
  const type = types.find((t) => t.type_key === f.integration_type);
  const cat = type?.categories.find((c: any) => c.key === f.category);
  const act = useAct();
  const keyOk = /^[a-z0-9_.\-]{3,128}$/.test(f.key);
  const save = async () => {
    const r = await act.run(() => api.post<any>("/checks", {
      key: f.key, name: f.name, integration_type: f.integration_type, category: f.category, record_kind: f.record_kind, evaluator: f.evaluator,
      spec: f.evaluator === "threshold" ? { field: f.field, value_type: "number", operator: "lt", missing: "unknown" } : { field: f.field, healthy: [], warning: [], critical: [], missing: "unknown" },
      warning: null, critical: null, enabled: false,
    }), "Check created (disabled). Configure thresholds, then enable it.", ["/checks"]);
    if (r?.id) onCreated(r.id);
  };
  return (
    <Dialog open onOpenChange={onClose} title="Create custom check" description="Define a check over any attribute an integration already collects — no code change is needed. It is created disabled so you can set thresholds first."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!f.name.trim() || !keyOk || !f.category || !f.record_kind || !f.field.trim()} onClick={save}>Create</Button></>}>
      <div className="space-y-3">
        <Field label="Name" required>{(id) => <Input id={id} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value, key: f.key || "" })} />}</Field>
        <Field label="Key" required hint="Unique identifier, e.g. custom.vm.cpu_ready — lower-case letters, digits, dots, hyphens, underscores" error={f.key && !keyOk ? "Not a valid key" : undefined}>{(id) => <Input id={id} className="font-mono" value={f.key} onChange={(e) => setF({ ...f, key: e.target.value })} />}</Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Integration" required>{(id) => <Select id={id} value={f.integration_type} onChange={(e) => setF({ ...f, integration_type: e.target.value, category: "", record_kind: "" })}>{types.map((t) => <option key={t.type_key} value={t.type_key}>{t.display_name}</option>)}</Select>}</Field>
          <Field label="Data category" required>{(id) => <Select id={id} value={f.category} onChange={(e) => { const c = type?.categories.find((x: any) => x.key === e.target.value); setF({ ...f, category: e.target.value, record_kind: c?.kinds[0] ?? "" }); }}><option value="">Select…</option>{(type?.categories ?? []).map((c: any) => <option key={c.key} value={c.key}>{c.label}</option>)}</Select>}</Field>
          <Field label="Record kind" required>{(id) => <Select id={id} value={f.record_kind} onChange={(e) => setF({ ...f, record_kind: e.target.value })}>{(cat?.kinds ?? []).map((k: string) => <option key={k}>{k}</option>)}</Select>}</Field>
          <Field label="Evaluation" required>{(id) => <Select id={id} value={f.evaluator} onChange={(e) => setF({ ...f, evaluator: e.target.value })}><option value="threshold">Threshold (numeric, age, version)</option><option value="state">State mapping (enumerations, true/false)</option></Select>}</Field>
        </div>
        <Field label="Attribute" required hint="Attribute name on the collected record, e.g. free_pct or custom.backupRequired. Browse a record to see the available attributes.">{(id) => <Input id={id} className="font-mono" value={f.field} onChange={(e) => setF({ ...f, field: e.target.value })} />}</Field>
      </div>
    </Dialog>
  );
}
