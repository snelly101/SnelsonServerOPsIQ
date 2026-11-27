import { useQuery } from "@tanstack/react-query";
import { Mail, MessagesSquare, Pencil, Plus, Send, Trash2 } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { DataTable } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader } from "@/components/ui/misc";
import { SeverityBadge } from "@/components/ui/status";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { formatDateTime, formatMinutes } from "@/lib/utils";
import { ChipSelect, ConfirmDialog, OpStatus, QueryBody, ReadOnlyNote, SimpleTable, TagInput, Toggle, useAct } from "./shared";

const DELIVERY: Record<string, { status: string; label: string }> = {
  sent: { status: "ok", label: "Sent" }, pending: { status: "unknown", label: "Pending" }, digest_queued: { status: "unknown", label: "Queued for digest" },
  failed: { status: "warning", label: "Failed — will retry" }, dead: { status: "error", label: "Failed permanently" }, suppressed_maintenance: { status: "unknown", label: "Suppressed (maintenance)" },
};

export function Notifications() {
  const { can } = useAuth();
  const edit = can("notifications.write");
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") ?? "rules";
  const meta = useMeta();
  const events: Record<string, string> = meta.data?.notification_events ?? {};
  const names: Record<string, string> = Object.fromEntries((meta.data?.integration_types ?? []).map((t: any) => [t.type_key, t.display_name]));
  const ch = useQuery<any[]>({ queryKey: ["/notifications/channels"], queryFn: () => api.get("/notifications/channels") });
  const rules = useQuery<any[]>({ queryKey: ["/notifications/rules"], queryFn: () => api.get("/notifications/rules") });
  const chName = (id: string) => ch.data?.find((c) => c.id === id)?.name ?? "deleted channel";
  const [chForm, setChForm] = useState<any>(null);
  const [ruleForm, setRuleForm] = useState<any>(null);
  const [del, setDel] = useState<{ kind: "channels" | "rules"; item: any } | null>(null);
  const act = useAct();
  const blankRule = { name: "", event_types: [], min_severity: "warning", integration_types: [], channel_ids: [], mode: "immediate", digest_cron: "0 8 * * *", cooldown_minutes: 240, escalate: false, escalate_after_minutes: 60, escalation_channel_ids: [], enabled: true };
  return (
    <>
      <PageHeader title="Notification Rules" description="E-mail and Microsoft Teams notifications. Issue notifications fire on transitions (new, recurring, escalated) — an unchanged issue is not re-sent every collection cycle, and each rule has a cooldown." />
      {!edit && <ReadOnlyNote permission="notifications.write" what="notification settings" />}
      <Tabs value={tab} onValueChange={(v) => setSp(v === "rules" ? {} : { tab: v }, { replace: true })}>
        <TabsList><TabsTrigger value="rules">Rules</TabsTrigger><TabsTrigger value="channels">Channels</TabsTrigger><TabsTrigger value="history">Delivery history</TabsTrigger></TabsList>
        <TabsContent value="rules">
          <Card>
            <CardHeader title="Rules" actions={edit && <Button size="sm" onClick={() => setRuleForm(blankRule)} disabled={!ch.data?.length} title={ch.data?.length ? undefined : "Create a channel first"}><Plus />Add rule</Button>} />
            <QueryBody q={rules}>{() => (
              <SimpleTable<any> rows={rules.data!} rowKey={(r) => r.id} empty={ch.data?.length ? "No notification rules exist, so nothing is sent." : "No notification rules exist. Create a channel first, then a rule."}
                cols={[
                  { header: "Rule", cell: (r) => <span className={r.enabled ? "font-medium" : "font-medium text-fg-muted"}>{r.name}{!r.enabled && <Badge className="ml-1.5">disabled</Badge>}</span> },
                  { header: "Events", cell: (r) => <span className="flex flex-wrap gap-1">{r.event_types.map((e: string) => <Badge key={e} tone="outline">{events[e] ?? e}</Badge>)}</span> },
                  { header: "Minimum severity", cell: (r) => <SeverityBadge severity={r.min_severity} /> },
                  { header: "Integrations", cell: (r) => r.integration_types.length ? r.integration_types.map((t: string) => names[t] ?? t).join(", ") : <span className="text-fg-subtle">All</span> },
                  { header: "Delivery", cell: (r) => r.mode === "digest" ? <>Digest <code className="font-mono text-xs">{r.digest_cron}</code></> : "Immediate" },
                  { header: "Cooldown", cell: (r) => formatMinutes(r.cooldown_minutes) },
                  { header: "Escalation", cell: (r) => r.escalate_after_minutes ? `after ${formatMinutes(r.escalate_after_minutes)} unacknowledged` : <span className="text-fg-subtle">—</span> },
                  { header: "Channels", cell: (r) => r.channel_ids.map(chName).join(", ") },
                  { header: "", align: "right", cell: (r) => edit && <span className="inline-flex gap-1"><Button size="icon" variant="ghost" aria-label={`Edit ${r.name}`} onClick={() => setRuleForm({ ...r, escalate: !!r.escalate_after_minutes, escalate_after_minutes: r.escalate_after_minutes ?? 60, digest_cron: r.digest_cron ?? "0 8 * * *" })}><Pencil /></Button><Button size="icon" variant="ghost" aria-label={`Delete ${r.name}`} onClick={() => setDel({ kind: "rules", item: r })}><Trash2 /></Button></span> },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
        <TabsContent value="channels">
          <Card>
            <CardHeader title="Channels" description="Teams delivery uses a Workflows (Power Automate) webhook — the supported replacement for retired Office 365 connectors. The URL is stored encrypted and never shown again."
              actions={edit && <Button size="sm" onClick={() => setChForm({ name: "", type: "email", recipients: [], webhook_url: "", enabled: true })}><Plus />Add channel</Button>} />
            <QueryBody q={ch}>{() => (
              <SimpleTable<any> rows={ch.data!} rowKey={(c) => c.id} empty="No channels exist. Add an e-mail distribution list or a Teams workflow to receive notifications."
                cols={[
                  { header: "Channel", cell: (c) => <span className="inline-flex items-center gap-1.5 font-medium">{c.type === "email" ? <Mail className="size-3.5 text-fg-subtle" aria-hidden /> : <MessagesSquare className="size-3.5 text-fg-subtle" aria-hidden />}{c.name}</span> },
                  { header: "Type", cell: (c) => (c.type === "email" ? "E-mail" : "Microsoft Teams") },
                  { header: "Destination", cell: (c) => c.type === "email" ? (c.config?.recipients ?? []).join(", ") : c.has_webhook ? <span className="text-fg-muted">Workflow URL stored (hidden)</span> : <span className="text-warn">No workflow URL</span> },
                  { header: "State", cell: (c) => c.enabled ? <OpStatus status="ok" label="Enabled" /> : <OpStatus status="unknown" label="Disabled" /> },
                  { header: "", align: "right", cell: (c) => edit && (
                    <span className="inline-flex gap-1">
                      <Button size="sm" disabled={act.busy} onClick={async () => { const r = await act.run(() => api.post<any>(`/notifications/channels/${c.id}/test`), "Test notification queued — the result appears in Delivery history once the scheduler has processed it.", ["/notifications/deliveries"]); if (r) setSp({ tab: "history" }, { replace: true }); }}><Send />Test</Button>
                      <Button size="icon" variant="ghost" aria-label={`Edit ${c.name}`} onClick={() => setChForm({ id: c.id, name: c.name, type: c.type, recipients: c.config?.recipients ?? [], webhook_url: "", enabled: c.enabled, has_webhook: c.has_webhook })}><Pencil /></Button>
                      <Button size="icon" variant="ghost" aria-label={`Delete ${c.name}`} onClick={() => setDel({ kind: "channels", item: c })}><Trash2 /></Button>
                    </span>) },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
        <TabsContent value="history">
          <DataTable<any> tableId="notification-deliveries" endpoint="/notifications/deliveries" rowKey={(d) => d.id} defaultSort="-created_at" exportName={false} refetchInterval={15_000}
            columns={[
              { id: "created", header: "Created", sortKey: "created_at", pinned: true, width: 165, cell: (d) => formatDateTime(d.created_at) },
              { id: "status", header: "Status", sortKey: "status", width: 190, cell: (d) => <OpStatus status={DELIVERY[d.status]?.status ?? "unknown"} label={DELIVERY[d.status]?.label ?? d.status} /> },
              { id: "event", header: "Event", width: 190, cell: (d) => events[d.event_type] ?? d.event_type },
              { id: "channel", header: "Channel", width: 150, cell: (d) => d.channel_name },
              { id: "subject", header: "Subject", width: 420, cell: (d) => d.subject },
              { id: "attempts", header: "Attempts", align: "right", width: 90, cell: (d) => d.attempts },
              { id: "sent", header: "Sent", width: 165, cell: (d) => formatDateTime(d.sent_at) },
              { id: "error", header: "Last error", width: 320, cell: (d) => d.last_error && d.status !== "sent" ? <span className="text-xs text-crit">{d.last_error}</span> : <span className="text-fg-subtle">—</span> },
              { id: "next", header: "Next attempt", width: 165, defaultHidden: true, cell: (d) => (d.status === "failed" ? formatDateTime(d.next_attempt_at) : "—") },
            ]}
            filters={[{ key: "status", label: "Status", type: "select", options: Object.entries(DELIVERY).map(([k, v]) => ({ value: k, label: v.label })) }, { key: "event_type", label: "Event", type: "select", options: [...Object.entries(events), ["digest", "Digest"]].map(([k, l]) => ({ value: k, label: l })) }]}
            quickFilters={[{ id: "problems", label: "Failed permanently", filters: { status: "dead" } }, { id: "retry", label: "Retrying", filters: { status: "failed" } }, { id: "suppressed", label: "Suppressed by maintenance", filters: { status: "suppressed_maintenance" } }]}
            emptyTitle="No notifications have been generated" emptyBody="Deliveries appear here with their status, attempts and any error." />
        </TabsContent>
      </Tabs>

      {chForm && <ChannelDialog initial={chForm} onClose={() => setChForm(null)} />}
      {ruleForm && <RuleDialog initial={ruleForm} channels={ch.data ?? []} events={events} names={names} onClose={() => setRuleForm(null)} />}
      <ConfirmDialog open={!!del} onOpenChange={() => setDel(null)} title={`Delete ${del?.kind === "rules" ? "rule" : "channel"}?`} danger confirmLabel="Delete" busy={act.busy}
        onConfirm={async () => { await act.run(() => api.del(`/notifications/${del!.kind}/${del!.item.id}`), "Deleted", [`/notifications/${del!.kind}`]); setDel(null); }}>
        <p>“{del?.item.name}” will be removed.{del?.kind === "channels" && " Rules that use only this channel will stop delivering."} Delivery history is kept.</p>
      </ConfirmDialog>
    </>
  );
}

function ChannelDialog({ initial, onClose }: { initial: any; onClose: () => void }) {
  const [c, setC] = useState(initial);
  const act = useAct();
  const valid = c.name.trim() && (c.type === "email" ? c.recipients.length > 0 : c.has_webhook || /^https:\/\//.test(c.webhook_url));
  const save = async () => {
    const b = { name: c.name.trim(), type: c.type, recipients: c.type === "email" ? c.recipients : [], webhook_url: c.type === "teams" && c.webhook_url ? c.webhook_url : null, enabled: c.enabled };
    const ok = await act.run(() => (c.id ? api.put(`/notifications/channels/${c.id}`, b) : api.post("/notifications/channels", b)), "Channel saved", ["/notifications/channels"]);
    if (ok) onClose();
  };
  return (
    <Dialog open onOpenChange={onClose} title={c.id ? "Edit channel" : "Add channel"} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!valid} onClick={save}>Save</Button></>}>
      <div className="space-y-3">
        <Field label="Name" required>{(i) => <Input id={i} value={c.name} onChange={(e) => setC({ ...c, name: e.target.value })} />}</Field>
        <Field label="Type" required>{(i) => <Select id={i} disabled={!!c.id} value={c.type} onChange={(e) => setC({ ...c, type: e.target.value })}><option value="email">E-mail</option><option value="teams">Microsoft Teams (Workflows webhook)</option></Select>}</Field>
        {c.type === "email" ? (
          <Field label="Recipients" required hint="Press Enter after each address">{(i) => <TagInput id={i} value={c.recipients} onChange={(v) => setC({ ...c, recipients: v })} placeholder="ops-team@example.com" />}</Field>
        ) : (
          <Field label="Teams workflow URL" required={!c.has_webhook} hint={c.has_webhook ? "A URL is stored. Leave blank to keep it; enter a new one to replace it." : "From a Teams “When a Teams webhook request is received” workflow. Must be https on an approved Microsoft host."}>{(i) =>
            <Input id={i} type="password" autoComplete="off" placeholder={c.has_webhook ? "•••••••• (unchanged)" : "https://…"} value={c.webhook_url} onChange={(e) => setC({ ...c, webhook_url: e.target.value })} />}</Field>
        )}
        <Toggle label="Enabled" checked={c.enabled} onChange={(v) => setC({ ...c, enabled: v })} />
      </div>
    </Dialog>
  );
}

function RuleDialog({ initial, channels, events, names, onClose }: { initial: any; channels: any[]; events: Record<string, string>; names: Record<string, string>; onClose: () => void }) {
  const [r, setR] = useState(initial);
  const act = useAct();
  const chOpts = channels.map((c) => ({ value: c.id, label: `${c.name} (${c.type})` }));
  const valid = r.name.trim() && r.event_types.length && r.channel_ids.length && (r.mode !== "digest" || r.digest_cron.trim());
  const save = async () => {
    const b = { name: r.name.trim(), event_types: r.event_types, min_severity: r.min_severity, integration_types: r.integration_types, channel_ids: r.channel_ids, mode: r.mode,
      digest_cron: r.mode === "digest" ? r.digest_cron.trim() : null, cooldown_minutes: Number(r.cooldown_minutes), escalate_after_minutes: r.escalate ? Number(r.escalate_after_minutes) : null,
      escalation_channel_ids: r.escalate ? r.escalation_channel_ids : [], enabled: r.enabled };
    const ok = await act.run(() => (r.id ? api.put(`/notifications/rules/${r.id}`, b) : api.post("/notifications/rules", b)), "Rule saved", ["/notifications/rules"]);
    if (ok) onClose();
  };
  return (
    <Dialog open onOpenChange={onClose} size="lg" title={r.id ? "Edit notification rule" : "Add notification rule"} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!valid} onClick={save}>Save rule</Button></>}>
      <div className="space-y-3">
        <Field label="Name" required>{(i) => <Input id={i} value={r.name} onChange={(e) => setR({ ...r, name: e.target.value })} />}</Field>
        <Field label="Notify on" required>{() => <ChipSelect label="Events" options={Object.entries(events).filter(([k]) => k !== "test").map(([k, l]) => ({ value: k, label: l }))} value={r.event_types} onChange={(v) => setR({ ...r, event_types: v })} />}</Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Minimum severity" hint="Applies to issue events">{(i) => <Select id={i} value={r.min_severity} onChange={(e) => setR({ ...r, min_severity: e.target.value })}><option value="info">Informational and above</option><option value="warning">Warning and above</option><option value="critical">Critical only</option></Select>}</Field>
          <Field label="Cooldown (minutes)" hint="The same unchanged subject is not re-sent within this period">{(i) => <Input id={i} type="number" min={0} max={10080} value={r.cooldown_minutes} onChange={(e) => setR({ ...r, cooldown_minutes: e.target.value })} />}</Field>
        </div>
        <Field label="Only for integrations" hint="None selected = all integrations">{() => <ChipSelect label="Integrations" options={Object.entries(names).map(([k, l]) => ({ value: k, label: l }))} value={r.integration_types} onChange={(v) => setR({ ...r, integration_types: v })} />}</Field>
        <Field label="Send to" required>{() => <ChipSelect label="Channels" options={chOpts} value={r.channel_ids} onChange={(v) => setR({ ...r, channel_ids: v })} />}</Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Delivery">{(i) => <Select id={i} value={r.mode} onChange={(e) => setR({ ...r, mode: e.target.value })}><option value="immediate">Immediately</option><option value="digest">Scheduled digest</option></Select>}</Field>
          {r.mode === "digest" && <Field label="Digest schedule (cron)" required hint="Evaluated in the operational timezone, e.g. “0 8 * * 1-5”">{(i) => <Input id={i} className="font-mono" value={r.digest_cron} onChange={(e) => setR({ ...r, digest_cron: e.target.value })} />}</Field>}
        </div>
        <div className="rounded border border-border p-2.5 space-y-2.5">
          <Toggle label="Escalate critical issues that stay unacknowledged" checked={r.escalate} onChange={(v) => setR({ ...r, escalate: v })} />
          {r.escalate && (<>
            <Field label="Escalate after (minutes)">{(i) => <Input id={i} type="number" className="w-32" min={5} max={10080} value={r.escalate_after_minutes} onChange={(e) => setR({ ...r, escalate_after_minutes: e.target.value })} />}</Field>
            <Field label="Escalate to" hint="None selected = the rule's own channels">{() => <ChipSelect label="Escalation channels" options={chOpts} value={r.escalation_channel_ids} onChange={(v) => setR({ ...r, escalation_channel_ids: v })} />}</Field>
          </>)}
        </div>
        <Toggle label="Enabled" checked={r.enabled} onChange={(v) => setR({ ...r, enabled: v })} />
      </div>
    </Dialog>
  );
}
