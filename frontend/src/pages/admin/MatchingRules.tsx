import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowLeftRight, ArrowUp, FlaskConical, Pencil, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatNumber, titleCase } from "@/lib/utils";
import { ChipSelect, ConfirmDialog, OpStatus, QueryBody, ReadOnlyNote, SimpleTable, Toggle, useAct } from "./shared";

interface Cond { anchor: string; target_anchor: string | null; transforms: any[]; required: boolean }
interface Rule { id?: string; name: string; description: string; source_type: string; target_type: string | null; instance_id: string | null; asset_types: string[]; conditions: Cond[]; filters: any[]; priority: number; confidence: number; auto_link: boolean; enabled: boolean; version?: number; built_in?: boolean }

const TRANSFORM_HELP: Record<string, string> = {
  lower: "Case-insensitive", upper: "Upper-case", trim: "Trim spaces", strip_whitespace: "Remove all whitespace", strip_domain: "Remove domain suffix",
  normalise_serial: "Normalise serial number", normalise_mac: "Normalise MAC address", normalise_uuid: "Normalise UUID",
};
const tName = (t: any) => (typeof t === "string" ? t : t?.name);
const body = (r: Rule) => ({ name: r.name, description: r.description, source_type: r.source_type, target_type: r.target_type || null, instance_id: r.instance_id || null, asset_types: r.asset_types,
  conditions: r.conditions.map((c) => ({ anchor: c.anchor, target_anchor: c.target_anchor || null, transforms: c.transforms, required: c.required })), filters: r.filters ?? [], priority: Number(r.priority), confidence: Number(r.confidence), auto_link: r.auto_link, enabled: r.enabled });

export function MatchingRules() {
  const { can } = useAuth();
  const edit = can("correlation.rules");
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") ?? "rules";
  const meta = useMeta();
  const names: Record<string, string> = Object.fromEntries((meta.data?.integration_types ?? []).map((t: any) => [t.type_key, t.display_name]));
  const q = useQuery<Rule[]>({ queryKey: ["/correlation/rules"], queryFn: () => api.get("/correlation/rules") });
  const settings = useQuery<any>({ queryKey: ["/settings"], queryFn: () => api.get("/settings") });
  const threshold = Number(settings.data?.correlation?.value?.auto_link_threshold ?? 0.85);
  const [form, setForm] = useState<Rule | null>(null);
  const [del, setDel] = useState<Rule | null>(null);
  const [preview, setPreview] = useState<any>(null);
  const [applyOpen, setApplyOpen] = useState(false);
  const act = useAct();
  const dryRunSaved = async () => { const r = await act.run(() => api.post<any>("/correlation/dry-run", { drafts: [], replace_rule_ids: [] })); if (r) setPreview({ title: "Preview of the saved rule set", data: r }); };
  const blank: Rule = { name: "", description: "", source_type: meta.data?.integration_types?.[0]?.type_key ?? "", target_type: null, instance_id: null, asset_types: [], conditions: [{ anchor: "serial_number", target_anchor: null, transforms: ["normalise_serial"], required: true }], filters: [], priority: 100, confidence: 0.9, auto_link: true, enabled: true };
  return (
    <>
      <PageHeader title="Asset Matching Rules" description="Rules that correlate records from different platforms into one canonical asset. Automatic linking only happens when every required anchor matches exactly one compatible asset; everything else becomes a suggestion for an engineer. Weak identifiers (IP address, username) can never be anchors."
        actions={edit && <><Button onClick={dryRunSaved} loading={act.busy}><FlaskConical />Dry run saved rules</Button><Button onClick={() => setApplyOpen(true)}>Apply to existing assets</Button><Button variant="primary" onClick={() => setForm(blank)}><Plus />Add rule</Button></>} />
      {!edit && <ReadOnlyNote permission="correlation.rules" what="matching rules" />}
      <Tabs value={tab} onValueChange={(v) => setSp(v === "rules" ? {} : { tab: v }, { replace: true })}>
        <TabsList><TabsTrigger value="rules">Matching rules</TabsTrigger><TabsTrigger value="precedence">Attribute precedence</TabsTrigger></TabsList>
        <TabsContent value="rules">
          <Card>
            <CardHeader title="Rules, in evaluation order" description={<>Lower priority numbers are evaluated first. Rules work in both directions. A match links automatically only when the rule allows it and its confidence reaches the auto-link threshold (currently {threshold}; change it in <Link className="text-accent hover:underline" to="/admin/settings">System Settings</Link>).</>} />
            <QueryBody q={q}>{() => (
              <SimpleTable<Rule> rows={q.data!} rowKey={(r) => r.id!} empty="No matching rules exist. Every inventory record will become its own asset until a rule is added."
                cols={[
                  { header: "#", align: "right", cell: (r) => r.priority },
                  { header: "Rule", cell: (r) => <><span className={r.enabled ? "font-medium" : "font-medium text-fg-muted"}>{r.name}</span><span className="block text-xs text-fg-subtle">v{r.version}{r.built_in && " · illustrative default"}{r.asset_types.length > 0 && ` · ${r.asset_types.map(titleCase).join(", ")}`}</span></> },
                  { header: "Between", cell: (r) => <span className="inline-flex items-center gap-1.5 text-xs"><Badge>{r.source_type === "*" ? "any platform" : names[r.source_type] ?? r.source_type}</Badge><ArrowLeftRight className="size-3 text-fg-subtle" aria-label="and" /><Badge>{r.target_type ? names[r.target_type] ?? r.target_type : "any platform"}</Badge></span> },
                  { header: "Anchors", cell: (r) => <span className="flex flex-wrap gap-1">{r.conditions.map((c, i) => <Badge key={i} tone={c.required ? "accent" : "outline"} title={c.required ? "Required" : "Supporting"}>{c.anchor}{c.target_anchor && c.target_anchor !== c.anchor ? ` → ${c.target_anchor}` : ""}{!c.required && " (supporting)"}</Badge>)}</span> },
                  { header: "Confidence", align: "right", cell: (r) => r.confidence.toFixed(2) },
                  { header: "On match", cell: (r) => r.auto_link && r.confidence >= threshold ? <OpStatus status="ok" label="Link automatically" /> : <OpStatus status="unknown" label="Suggest only" /> },
                  { header: "State", cell: (r) => r.enabled ? "Enabled" : <span className="text-fg-subtle">Disabled</span> },
                  { header: "", align: "right", cell: (r) => edit && <span className="inline-flex gap-1"><Button size="icon" variant="ghost" aria-label={`Edit ${r.name}`} onClick={() => setForm({ ...r, description: r.description ?? "" })}><Pencil /></Button><Button size="icon" variant="ghost" aria-label={`Delete ${r.name}`} onClick={() => setDel(r)}><Trash2 /></Button></span> },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
        <TabsContent value="precedence"><Precedence edit={edit} names={names} /></TabsContent>
      </Tabs>
      {form && <RuleBuilder initial={form} meta={meta.data} names={names} threshold={threshold} onClose={() => setForm(null)} />}
      {preview && <Dialog open onOpenChange={() => setPreview(null)} size="lg" title={preview.title} description="Nothing has been changed." footer={<Button onClick={() => setPreview(null)}>Close</Button>}><DryRunResult data={preview.data} names={names} /></Dialog>}
      <ConfirmDialog open={!!del} onOpenChange={() => setDel(null)} title="Delete matching rule?" danger confirmLabel="Delete rule" busy={act.busy}
        onConfirm={async () => { await act.run(() => api.del(`/correlation/rules/${del!.id}`), "Rule deleted", ["/correlation/rules"]); setDel(null); }}>
        <p>“{del?.name}” will no longer be used for new matches. Existing links are not removed — review them under Asset Correlation, where each can be reverted.</p>
      </ConfirmDialog>
      <ConfirmDialog open={applyOpen} onOpenChange={setApplyOpen} title="Apply rules to existing assets?" confirmLabel="Apply" busy={act.busy}
        onConfirm={async () => { const r = await act.run(() => api.post<any>("/correlation/apply"), undefined, ["/assets", "/correlation"]); setApplyOpen(false); if (r) setPreview({ title: "Rules applied", data: { applied: r } }); }}>
        <p>Re-evaluates assets that currently have a single source record against the saved rules. Confident matches are linked, others become suggestions. Existing links are never split automatically, and every link can be reverted.</p>
        <p>Run a dry run first to see the effect.</p>
      </ConfirmDialog>
    </>
  );
}

function RuleBuilder({ initial, meta, names, threshold, onClose }: { initial: Rule; meta: any; names: Record<string, string>; threshold: number; onClose: () => void }) {
  const [r, setR] = useState<Rule>(initial);
  const [result, setResult] = useState<any>(null);
  const [stale, setStale] = useState(false);
  const act = useAct();
  const up = (patch: Partial<Rule>) => { setR({ ...r, ...patch }); setStale(true); };
  const anchors: [string, string][] = Object.entries(meta?.anchors ?? {});
  const types: any[] = meta?.integration_types ?? [];
  const setCond = (i: number, patch: Partial<Cond>) => up({ conditions: r.conditions.map((c, j) => (j === i ? { ...c, ...patch } : c)) });
  const move = (i: number, d: number) => { const c = [...r.conditions]; [c[i], c[i + d]] = [c[i + d], c[i]]; up({ conditions: c }); };
  const hasRequired = r.conditions.some((c) => c.required);
  const valid = r.name.trim() && r.source_type && r.conditions.length > 0 && hasRequired;
  const dry = async () => { const res = await act.run(() => api.post<any>("/correlation/dry-run", { drafts: [body(r)], replace_rule_ids: r.id ? [r.id] : [] })); if (res) { setResult(res); setStale(false); } };
  const save = async () => { const ok = await act.run(() => (r.id ? api.put(`/correlation/rules/${r.id}`, body(r)) : api.post("/correlation/rules", body(r))), "Rule saved. It applies to newly collected records; use “Apply to existing assets” for the current inventory.", ["/correlation/rules"]); if (ok) onClose(); };
  const simple = Object.keys(TRANSFORM_HELP);
  return (
    <Dialog open onOpenChange={onClose} size="lg" title={r.id ? "Edit matching rule" : "Add matching rule"} description="Build the rule, preview its effect with a dry run, then save."
      footer={<><Button onClick={onClose}>Cancel</Button><Button onClick={dry} loading={act.busy} disabled={!valid}><FlaskConical />Dry run</Button><Button variant="primary" loading={act.busy} disabled={!valid} onClick={save}>{result && !stale ? "Save rule" : "Save without preview"}</Button></>}>
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Rule name" required>{(i) => <Input id={i} value={r.name} onChange={(e) => up({ name: e.target.value })} />}</Field>
          <Field label="Priority" hint="1–1000; lower is evaluated first">{(i) => <Input id={i} type="number" min={1} max={1000} value={r.priority} onChange={(e) => up({ priority: Number(e.target.value) })} />}</Field>
          <Field label="Records from" required>{(i) => <Select id={i} value={r.source_type} onChange={(e) => up({ source_type: e.target.value })}><option value="*">Any platform</option>{types.map((t) => <option key={t.type_key} value={t.type_key}>{t.display_name}</option>)}</Select>}</Field>
          <Field label="Match against" hint="Rules are symmetric: either side may arrive first">{(i) => <Select id={i} value={r.target_type ?? ""} onChange={(e) => up({ target_type: e.target.value || null })}><option value="">Any platform</option>{types.map((t) => <option key={t.type_key} value={t.type_key}>{t.display_name}</option>)}</Select>}</Field>
        </div>
        <Field label="Limit to asset types" hint="None selected = all asset types">{() => <ChipSelect label="Asset types" options={(meta?.asset_types ?? []).map((t: string) => ({ value: t, label: titleCase(t) }))} value={r.asset_types} onChange={(v) => up({ asset_types: v })} />}</Field>

        <section>
          <h3 className="label mb-1.5">Matching anchors</h3>
          <ol className="space-y-2">
            {r.conditions.map((c, i) => {
              const custom = c.transforms.filter((t) => !simple.includes(tName(t)));
              return (
                <li key={i} className="rounded-md border border-border p-2.5">
                  <div className="flex items-end gap-2">
                    <span className="mb-1.5 w-5 text-xs text-fg-subtle tabular">{i + 1}.</span>
                    <Field label="Identifier on this side">{(id) => <Select id={id} className="w-44" value={c.anchor} onChange={(e) => setCond(i, { anchor: e.target.value })}>{anchors.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
                    <Field label="Compared with (other side)">{(id) => <Select id={id} className="w-44" value={c.target_anchor ?? ""} onChange={(e) => setCond(i, { target_anchor: e.target.value || null })}><option value="">Same identifier</option>{anchors.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
                    <Field label="Role">{(id) => <Select id={id} className="w-32" value={c.required ? "required" : "supporting"} onChange={(e) => setCond(i, { required: e.target.value === "required" })}><option value="required">Required</option><option value="supporting">Supporting</option></Select>}</Field>
                    <span className="ml-auto inline-flex gap-0.5 mb-0.5">
                      <Button size="icon" variant="ghost" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}><ArrowUp /></Button>
                      <Button size="icon" variant="ghost" aria-label="Move down" disabled={i === r.conditions.length - 1} onClick={() => move(i, 1)}><ArrowDown /></Button>
                      <Button size="icon" variant="ghost" aria-label="Remove anchor" disabled={r.conditions.length === 1} onClick={() => up({ conditions: r.conditions.filter((_, j) => j !== i) })}><Trash2 /></Button>
                    </span>
                  </div>
                  <div className="mt-2 pl-7">
                    <span className="text-xs text-fg-muted">Normalisation before comparing{!c.required && " · supporting anchors add confidence when they also match"}:</span>
                    <div className="mt-1"><ChipSelect label="Transforms" options={simple.map((t) => ({ value: t, label: TRANSFORM_HELP[t] }))} value={c.transforms.map(tName).filter((t) => simple.includes(t))}
                      onChange={(v) => setCond(i, { transforms: [...v, ...custom] })} /></div>
                    {custom.map((t, k) => (
                      <span key={k} className="mt-1.5 mr-1.5 inline-flex items-center gap-1 rounded bg-muted px-1.5 py-px text-xs font-mono">{tName(t)}{t.pattern !== undefined && `: /${t.pattern}/ → “${t.replacement ?? ""}”`}{t.value !== undefined && `: ${t.value}`}
                        <button type="button" aria-label="Remove transform" onClick={() => setCond(i, { transforms: c.transforms.filter((x) => x !== t) })}><X className="size-3" /></button></span>
                    ))}
                    <CustomTransform onAdd={(t) => setCond(i, { transforms: [...c.transforms, t] })} />
                  </div>
                </li>
              );
            })}
          </ol>
          <Button size="sm" className="mt-2" onClick={() => up({ conditions: [...r.conditions, { anchor: "hostname", target_anchor: null, transforms: ["lower", "strip_domain"], required: false }] })}><Plus />Add anchor</Button>
          {!hasRequired && <p role="alert" className="mt-1.5 text-xs text-crit">At least one anchor must be required.</p>}
        </section>

        <div className="grid grid-cols-2 gap-3">
          <Field label={`Confidence weighting: ${Number(r.confidence).toFixed(2)}`} hint={`Auto-link threshold is ${threshold}. Each matching supporting anchor adds 0.03.`}>{(i) => <input id={i} type="range" min={0.1} max={0.99} step={0.01} className="w-full accent-[hsl(var(--accent))]" value={r.confidence} onChange={(e) => up({ confidence: Number(e.target.value) })} />}</Field>
          <div className="space-y-2 pt-1">
            <Toggle label="Link automatically on a unique match" checked={r.auto_link} onChange={(v) => up({ auto_link: v })} hint={r.auto_link && r.confidence < threshold ? "Confidence is below the threshold, so matches will still only be suggested." : "Off = always create a suggestion for an engineer."} />
            <Toggle label="Enabled" checked={r.enabled} onChange={(v) => up({ enabled: v })} />
          </div>
        </div>
        <Field label="Description">{(i) => <Textarea id={i} value={r.description} onChange={(e) => up({ description: e.target.value })} />}</Field>

        {result && (
          <section className="rounded-md border border-border p-3" aria-live="polite">
            <h3 className="text-sm font-semibold mb-2">Dry-run preview {stale && <span className="ml-2 text-xs font-normal text-warn">rule changed since this preview — run again</span>}</h3>
            <DryRunResult data={result} names={names} />
          </section>
        )}
      </div>
    </Dialog>
  );
}

function CustomTransform({ onAdd }: { onAdd: (t: any) => void }) {
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState("regex_replace");
  const [a, setA] = useState("");
  const [b, setB] = useState("");
  let bad = false;
  if (kind === "regex_replace" && a) { try { new RegExp(a); } catch { bad = true; } }
  if (!open) return <button type="button" className="mt-1.5 block text-xs text-accent hover:underline" onClick={() => setOpen(true)}>+ custom transformation</button>;
  return (
    <div className="mt-2 flex flex-wrap items-end gap-2">
      <Select aria-label="Transformation" className="w-40" value={kind} onChange={(e) => setKind(e.target.value)}><option value="regex_replace">Regex replace</option><option value="strip_prefix">Strip prefix</option><option value="strip_suffix">Strip suffix</option></Select>
      <Input aria-label={kind === "regex_replace" ? "Pattern" : "Text"} className="w-44 font-mono" placeholder={kind === "regex_replace" ? "pattern" : "text"} value={a} onChange={(e) => setA(e.target.value)} aria-invalid={bad} />
      {kind === "regex_replace" && <Input aria-label="Replacement" className="w-32 font-mono" placeholder="replacement" value={b} onChange={(e) => setB(e.target.value)} />}
      <Button size="sm" disabled={!a || bad} onClick={() => { onAdd(kind === "regex_replace" ? { name: kind, pattern: a, replacement: b } : { name: kind, value: a }); setA(""); setB(""); setOpen(false); }}>Add</Button>
      {bad && <span role="alert" className="text-xs text-crit">Invalid regular expression</span>}
    </div>
  );
}

const OUTCOME: Record<string, { label: string; status: string }> = { would_link: { label: "Would link", status: "ok" }, would_suggest: { label: "Would suggest", status: "unknown" }, ambiguous: { label: "Ambiguous", status: "warning" }, no_longer_matched: { label: "No longer matched", status: "warning" } };

function DryRunResult({ data, names }: { data: any; names: Record<string, string> }) {
  if (data.applied) return <p className="text-sm">{data.applied.linked} record(s) linked, {data.applied.suggested} suggestion(s) and {data.applied.ambiguous} ambiguous match(es) created. Review them under <Link className="text-accent hover:underline" to="/assets/correlation">Asset Correlation</Link>.</p>;
  return (
    <>
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 mb-2">
        <StatTile label="Records examined" value={formatNumber(data.records)} />
        <StatTile label="Would link automatically" value={formatNumber(data.would_link)} tone={data.would_link ? "ok" : "default"} />
        <StatTile label="Would be suggested" value={formatNumber(data.would_suggest)} />
        <StatTile label="Ambiguous" value={formatNumber(data.ambiguous)} tone={data.ambiguous ? "warn" : "default"} sub="several assets share the identifiers" />
        <StatTile label="No longer matched" value={formatNumber(data.no_longer_matched)} tone={data.no_longer_matched ? "warn" : "default"} sub="auto-linked today, no rule now" />
      </div>
      <p className="text-xs text-fg-muted mb-2">{formatNumber(data.unchanged)} record(s) unchanged. “No longer matched” links are listed for review only — they are never split automatically.</p>
      <SimpleTable<any> rows={data.examples ?? []} rowKey={(e) => e.record_id} emptyVariant="no-match" empty="This rule set would change nothing in the current inventory."
        cols={[
          { header: "Record", cell: (e) => <><Link className="font-medium hover:underline" to={`/records/${e.record_id}`}>{e.name}</Link><span className="block text-xs text-fg-subtle">{names[e.integration_type] ?? e.integration_type}</span></> },
          { header: "Outcome", cell: (e) => <OpStatus status={OUTCOME[e.outcome]?.status ?? "unknown"} label={OUTCOME[e.outcome]?.label ?? e.outcome} /> },
          { header: "Confidence", align: "right", cell: (e) => e.confidence?.toFixed(2) ?? "—" },
          { header: "Why", cell: (e) => <span className="text-xs">{e.reason?.rule && <span className="text-fg-muted">{e.reason.rule}: </span>}{(e.reason?.matched ?? []).map((m: any) => `${m.anchor} = ${m.value}${m.required ? "" : " (supporting)"}`).join("; ") || e.reason?.note || "—"}{e.reason?.note && e.reason?.matched?.length ? ` — ${e.reason.note}` : ""}</span> },
          { header: "Target asset", cell: (e) => e.target_asset_id ? <Link className="text-accent hover:underline text-xs" to={`/assets/${e.target_asset_id}`}>open</Link> : "—" },
        ]} />
      {(data.examples ?? []).length >= 50 && <p className="mt-1 text-xs text-fg-subtle">Showing the first 50 examples.</p>}
    </>
  );
}

function Precedence({ edit, names }: { edit: boolean; names: Record<string, string> }) {
  const q = useQuery<any[]>({ queryKey: ["/correlation/precedence"], queryFn: () => api.get("/correlation/precedence") });
  const act = useAct();
  const [adding, setAdding] = useState<Record<string, string>>({});
  const save = (attr: string, sources: string[]) => act.run(() => api.put(`/correlation/precedence/${attr}`, { sources }), `Precedence for ${attr.replace(/_/g, " ")} saved`, ["/correlation/precedence"]);
  return (
    <Card>
      <CardHeader title="Authoritative source per attribute" description="When platforms disagree, the first listed source that has a value wins; conflicting values from other sources are kept and shown on the asset. Attributes with no listed source use the most recently collected value. Changes apply as each asset is next refreshed." />
      <QueryBody q={q}>{() => (
        <SimpleTable<any> rows={q.data!} rowKey={(a) => a.attribute}
          cols={[
            { header: "Attribute", className: "w-48", cell: (a) => <><span className="font-medium">{titleCase(a.attribute)}</span>{a.customised && <Badge tone="accent" className="ml-1.5">customised</Badge>}</> },
            { header: "Sources, most authoritative first", cell: (a) => (
              <ol className="flex flex-wrap items-center gap-1.5">
                {a.sources.length === 0 && <li className="text-xs text-fg-subtle">{a.fallback}</li>}
                {a.sources.map((s: string, i: number) => (
                  <li key={s} className="inline-flex items-center gap-0.5 rounded border border-border pl-1.5 text-xs">
                    <span className="text-fg-subtle tabular">{i + 1}</span><span className="px-1">{names[s] ?? s}</span>
                    {edit && <>
                      <button type="button" aria-label={`Move ${names[s] ?? s} earlier`} disabled={i === 0 || act.busy} className="p-0.5 disabled:opacity-30 hover:bg-muted" onClick={() => { const n = [...a.sources]; [n[i - 1], n[i]] = [n[i], n[i - 1]]; save(a.attribute, n); }}><ArrowUp className="size-3" /></button>
                      <button type="button" aria-label={`Move ${names[s] ?? s} later`} disabled={i === a.sources.length - 1 || act.busy} className="p-0.5 disabled:opacity-30 hover:bg-muted" onClick={() => { const n = [...a.sources]; [n[i + 1], n[i]] = [n[i], n[i + 1]]; save(a.attribute, n); }}><ArrowDown className="size-3" /></button>
                      <button type="button" aria-label={`Remove ${names[s] ?? s}`} disabled={act.busy} className="p-0.5 hover:bg-muted" onClick={() => save(a.attribute, a.sources.filter((x: string) => x !== s))}><X className="size-3" /></button>
                    </>}
                  </li>
                ))}
              </ol>) },
            { header: "", align: "right", className: "w-64", cell: (a) => edit && (
              <span className="inline-flex gap-1">
                <Select aria-label={`Add source for ${a.attribute}`} className="h-7 w-44 text-xs" value={adding[a.attribute] ?? ""} onChange={(e) => setAdding({ ...adding, [a.attribute]: e.target.value })}>
                  <option value="">Add source…</option>{Object.entries(names).filter(([k]) => !a.sources.includes(k)).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
                <Button size="sm" disabled={!adding[a.attribute] || act.busy} onClick={() => { save(a.attribute, [...a.sources, adding[a.attribute]]); setAdding({ ...adding, [a.attribute]: "" }); }}>Add</Button>
              </span>) },
          ]} />
      )}</QueryBody>
    </Card>
  );
}
