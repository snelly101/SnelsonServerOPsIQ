import { useQuery } from "@tanstack/react-query";
import { Pencil, Plus, Repeat, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatDateTime } from "@/lib/utils";
import { ChipSelect, ConfirmDialog, fromLocalInput, OpStatus, QueryBody, ReadOnlyNote, SimpleTable, TagInput, Toggle, toLocalInput, useAct } from "./shared";

const SCOPES: Record<string, string> = { all: "Everything", integration: "Integration type", instance: "Integration instance", check: "Specific checks", asset: "Specific assets" };

export function Maintenance() {
  const { can } = useAuth();
  const edit = can("policies.write");
  const q = useQuery<any[]>({ queryKey: ["/maintenance-windows"], queryFn: () => api.get("/maintenance-windows"), refetchInterval: 60_000 });
  const inst = useQuery<any[]>({ queryKey: ["/integrations"], queryFn: () => api.get("/integrations") });
  const checks = useQuery<any[]>({ queryKey: ["/checks"], queryFn: () => api.get("/checks") });
  const meta = useMeta();
  const names: Record<string, string> = Object.fromEntries((meta.data?.integration_types ?? []).map((t: any) => [t.type_key, t.display_name]));
  const refLabel = (scope: string, ref: string) => scope === "integration" ? names[ref] ?? ref : scope === "instance" ? inst.data?.find((i) => i.id === ref)?.name ?? ref : scope === "check" ? checks.data?.find((c) => c.id === ref || c.key === ref)?.name ?? ref : ref;
  const [form, setForm] = useState<any>(null);
  const [del, setDel] = useState<any>(null);
  const act = useAct();
  const now = new Date();
  const blank = { name: "", reason: "", scope_type: "instance", scope_refs: [], starts: toLocalInput(now.toISOString()), ends: toLocalInput(new Date(now.getTime() + 2 * 3600_000).toISOString()), recurring: false, recurrence_cron: "0 22 * * 6", until: "", timezone: meta.data?.timezone ?? "Europe/London", suppress_notifications: true, enabled: true };
  return (
    <>
      <PageHeader title="Maintenance Windows" description="Planned work on infrastructure. A window can suppress notifications, but it never hides, alters or resolves technical health: results stay visible and are marked “Maintenance”."
        actions={edit && <Button variant="primary" onClick={() => setForm(blank)}><Plus />Add window</Button>} />
      {!edit && <ReadOnlyNote permission="policies.write" what="maintenance windows" />}
      <Card>
        <CardHeader title="Windows" />
        <QueryBody q={q}>{() => (
          <SimpleTable<any> rows={q.data!} rowKey={(w) => w.id} empty="No maintenance windows have been defined."
            cols={[
              { header: "Window", cell: (w) => <><span className="font-medium">{w.name}</span>{w.reason && <span className="block text-xs text-fg-muted">{w.reason}</span>}</> },
              { header: "Status", cell: (w) => !w.enabled ? <OpStatus status="unknown" label="Disabled" /> : w.active_now ? <OpStatus status="warning" label="Active now" /> : new Date(w.ends_at) < new Date() && !w.recurrence_cron ? <OpStatus status="unknown" label="Finished" /> : <OpStatus status="ok" label="Scheduled" /> },
              { header: "Scope", cell: (w) => <><Badge>{SCOPES[w.scope_type] ?? w.scope_type}</Badge>{w.scope_refs?.length > 0 && <span className="block text-xs text-fg-muted mt-0.5">{w.scope_refs.map((r: string) => refLabel(w.scope_type, r)).join(", ")}</span>}</> },
              { header: "When", cell: (w) => w.recurrence_cron
                ? <span className="inline-flex items-start gap-1.5"><Repeat className="size-3.5 mt-0.5 text-fg-subtle" aria-hidden /><span><code className="font-mono text-xs">{w.recurrence_cron}</code> <span className="text-xs text-fg-muted">{w.timezone}</span><span className="block text-xs text-fg-muted">for {Math.round((new Date(w.ends_at).getTime() - new Date(w.starts_at).getTime()) / 60000)} min · from {formatDateTime(w.starts_at)}{w.recurrence_until && ` until ${formatDateTime(w.recurrence_until)}`}</span></span></span>
                : <span className="text-xs">{formatDateTime(w.starts_at)} → {formatDateTime(w.ends_at)}</span> },
              { header: "Notifications", cell: (w) => (w.suppress_notifications ? "Suppressed" : "Sent as normal") },
              { header: "Owner", cell: (w) => w.owner_name },
              { header: "", align: "right", cell: (w) => edit && <span className="inline-flex gap-1">
                <Button size="icon" variant="ghost" aria-label={`Edit ${w.name}`} onClick={() => setForm({ id: w.id, name: w.name, reason: w.reason, scope_type: w.scope_type, scope_refs: w.scope_refs ?? [], starts: toLocalInput(w.starts_at), ends: toLocalInput(w.ends_at), recurring: !!w.recurrence_cron, recurrence_cron: w.recurrence_cron ?? "0 22 * * 6", until: toLocalInput(w.recurrence_until), timezone: w.timezone, suppress_notifications: w.suppress_notifications, enabled: w.enabled })}><Pencil /></Button>
                <Button size="icon" variant="ghost" aria-label={`Delete ${w.name}`} onClick={() => setDel(w)}><Trash2 /></Button></span> },
            ]} />
        )}</QueryBody>
      </Card>
      {form && <WindowDialog initial={form} names={names} instances={inst.data ?? []} checks={checks.data ?? []} onClose={() => setForm(null)} />}
      <ConfirmDialog open={!!del} onOpenChange={() => setDel(null)} title="Delete maintenance window?" danger confirmLabel="Delete" busy={act.busy}
        onConfirm={async () => { await act.run(() => api.del(`/maintenance-windows/${del.id}`), "Window deleted (audited)", ["/maintenance-windows"]); setDel(null); }}>
        <p>“{del?.name}” will be removed. Notifications for its scope are sent as normal from now on.</p>
      </ConfirmDialog>
    </>
  );
}

function WindowDialog({ initial, names, instances, checks, onClose }: { initial: any; names: Record<string, string>; instances: any[]; checks: any[]; onClose: () => void }) {
  const [w, setW] = useState(initial);
  const act = useAct();
  const s = fromLocalInput(w.starts), e = fromLocalInput(w.ends);
  const order = s && e && new Date(e) > new Date(s);
  const valid = w.name.trim() && order && (w.scope_type === "all" || w.scope_refs.length > 0) && (!w.recurring || w.recurrence_cron.trim());
  const save = async () => {
    const b = { name: w.name.trim(), reason: w.reason, scope_type: w.scope_type, scope_refs: w.scope_type === "all" ? [] : w.scope_refs, starts_at: s, ends_at: e, recurrence_cron: w.recurring ? w.recurrence_cron.trim() : null,
      recurrence_until: w.recurring ? fromLocalInput(w.until) : null, timezone: w.timezone, suppress_notifications: w.suppress_notifications, enabled: w.enabled };
    const ok = await act.run(() => (w.id ? api.put(`/maintenance-windows/${w.id}`, b) : api.post("/maintenance-windows", b)), "Maintenance window saved (audited)", ["/maintenance-windows"]);
    if (ok) onClose();
  };
  return (
    <Dialog open onOpenChange={onClose} size="lg" title={w.id ? "Edit maintenance window" : "Add maintenance window"} description="Health results remain visible during the window; only notifications can be suppressed."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!valid} onClick={save}>Save window</Button></>}>
      <div className="space-y-3">
        <Field label="Name" required>{(i) => <Input id={i} value={w.name} onChange={(ev) => setW({ ...w, name: ev.target.value })} />}</Field>
        <Field label="Reason">{(i) => <Textarea id={i} value={w.reason} onChange={(ev) => setW({ ...w, reason: ev.target.value })} />}</Field>
        <Field label="Applies to" required>{(i) => <Select id={i} value={w.scope_type} onChange={(ev) => setW({ ...w, scope_type: ev.target.value, scope_refs: [] })}>{Object.entries(SCOPES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
        {w.scope_type === "integration" && <ChipSelect label="Integration types" options={Object.entries(names).map(([k, l]) => ({ value: k, label: l }))} value={w.scope_refs} onChange={(v) => setW({ ...w, scope_refs: v })} />}
        {w.scope_type === "instance" && <ChipSelect label="Instances" options={instances.map((x) => ({ value: x.id, label: x.name }))} value={w.scope_refs} onChange={(v) => setW({ ...w, scope_refs: v })} />}
        {w.scope_type === "check" && <div className="max-h-40 overflow-auto"><ChipSelect label="Checks" options={checks.map((c) => ({ value: c.id, label: c.name }))} value={w.scope_refs} onChange={(v) => setW({ ...w, scope_refs: v })} /></div>}
        {w.scope_type === "asset" && <Field label="Asset IDs" hint="S.A.M. asset IDs (from the asset page URL); press Enter after each">{(i) => <TagInput id={i} value={w.scope_refs} onChange={(v) => setW({ ...w, scope_refs: v })} />}</Field>}
        <div className="grid grid-cols-2 gap-3">
          <Field label={w.recurring ? "First occurrence starts" : "Starts"} required hint="Your local time">{(i) => <Input id={i} type="datetime-local" value={w.starts} onChange={(ev) => setW({ ...w, starts: ev.target.value })} />}</Field>
          <Field label={w.recurring ? "First occurrence ends (sets the duration)" : "Ends"} required error={s && e && !order ? "End must be after start" : undefined}>{(i) => <Input id={i} type="datetime-local" value={w.ends} onChange={(ev) => setW({ ...w, ends: ev.target.value })} />}</Field>
        </div>
        <Toggle label="Recurring window" checked={w.recurring} onChange={(v) => setW({ ...w, recurring: v })} />
        {w.recurring && (
          <div className="grid grid-cols-3 gap-3">
            <Field label="Start times (cron)" required hint="“0 22 * * 6” = Saturdays 22:00">{(i) => <Input id={i} className="font-mono" value={w.recurrence_cron} onChange={(ev) => setW({ ...w, recurrence_cron: ev.target.value })} />}</Field>
            <Field label="Timezone" hint="IANA name; daylight saving is honoured">{(i) => <Input id={i} value={w.timezone} onChange={(ev) => setW({ ...w, timezone: ev.target.value })} />}</Field>
            <Field label="Repeat until" hint="Optional">{(i) => <Input id={i} type="datetime-local" value={w.until} onChange={(ev) => setW({ ...w, until: ev.target.value })} />}</Field>
          </div>
        )}
        <Toggle label="Suppress notifications during the window" checked={w.suppress_notifications} onChange={(v) => setW({ ...w, suppress_notifications: v })} hint="Suppressed notifications are recorded in delivery history. Issues are still detected and shown." />
        <Toggle label="Enabled" checked={w.enabled} onChange={(v) => setW({ ...w, enabled: v })} />
      </div>
    </Dialog>
  );
}
