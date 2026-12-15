import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CheckCheck, ExternalLink, EyeOff, MessageSquarePlus, Search as SearchIcon, ShieldOff, ShieldQuestion, Ticket, UserPlus, X } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { IssueActionDialog, type IssueDialogKind } from "@/components/issues/IssueDialogs";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/empty-state";
import { Badge, Card, CardHeader, JsonView, KeyValue, RelativeTime, Skeleton } from "@/components/ui/misc";
import { CLASSIFICATION_LABELS, MaintenanceBadge, SeverityBadge, WORKFLOW_LABELS } from "@/components/ui/status";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames } from "@/lib/queries";
import { formatDateTime, titleCase } from "@/lib/utils";
import { TechnicalStateTag } from "./Issues";

const ACTIVITY_LABELS: Record<string, string> = {
  detected: "Detected", recurred: "Returned (recurring)", resolved: "Resolved", state_unknown: "State unknown", severity_changed: "Severity changed",
  acknowledged: "Acknowledged", assigned: "Assigned", note: "Note", ticket_linked: "Helpdesk ticket linked", ticket_unlinked: "Helpdesk ticket removed",
  risk_accepted: "Risk accepted", risk_revoked: "Risk acceptance revoked", risk_expired: "Accepted risk expired", suppression_expired: "Suppression expired",
};
function activityText(a: any): string {
  const d = a.detail ?? {};
  const parts = [d.note, d.reason, d.to !== undefined ? `to ${d.to ?? "nobody"}` : null, d.number ? `ticket ${d.number}` : null, d.from && d.to === undefined ? `from ${d.from}` : null,
    d.method ? titleCase(d.method) : null, d.severity && a.action === "detected" ? d.severity : null, d.expires_at ? `expires ${formatDateTime(d.expires_at)}` : null,
    d.until ? `until ${formatDateTime(d.until)}` : null, d.recurrence ? `occurrence ${d.recurrence + 1}` : null];
  return parts.filter(Boolean).join(" · ");
}

export function IssueDetail() {
  const { id = "" } = useParams();
  const { can, me } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const names = useIntegrationNames();
  const q = useQuery<any>({ queryKey: ["/issues", id], queryFn: () => api.get(`/issues/${id}`) });
  const [dialog, setDialog] = useState<IssueDialogKind | null>(null);
  const simple = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post(`/issues/${id}/actions`, body),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["/issues"] }); toast.success("Issue updated"); },
    onError: (e: Error) => toast.error(e.message),
  });
  const unlink = useMutation({
    mutationFn: (tid: string) => api.del(`/issues/${id}/tickets/${tid}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["/issues"] }); toast.success("Ticket reference removed"); },
    onError: (e: Error) => toast.error(e.message),
  });

  if (q.isLoading) return <div className="space-y-3"><Skeleton className="h-10 w-2/3" /><Skeleton className="h-40" /><Skeleton className="h-64" /></div>;
  if (q.isError || !q.data) return <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>;
  const i = q.data;
  const write = can("issues.write");
  const resolved = i.technical_state === "resolved";
  const activeRisk = (i.accepted_risks ?? []).find((r: any) => r.status === "active");
  const canResolve = write && ["administrator", "it_manager"].includes(me.role);

  return (
    <>
      <Link to="/issues" className="inline-flex items-center gap-1 text-xs text-fg-muted hover:text-fg mb-2"><ArrowLeft className="size-3.5" /> Issues</Link>
      <header className="mb-4">
        <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
          <span className="tabular font-medium">{i.ref}</span>
          <span>·</span><span>{names[i.integration_type] ?? i.integration_type}{i.instance_name ? ` / ${i.instance_name}` : ""}</span>
          {i.origin === "native" ? <Badge tone="outline">Vendor-native alert</Badge> : <Badge tone="outline">Calculated by S.A.M.</Badge>}
          {i.in_maintenance && <MaintenanceBadge />}
        </div>
        <h1 className="mt-1 text-lg font-semibold tracking-tight break-words">{i.title}</h1>
        {i.description && <p className="mt-1 text-sm text-fg-muted max-w-4xl">{i.description}</p>}
        {write && (
          <div className="mt-3 flex flex-wrap gap-2">
            {!resolved && !i.acknowledged_at && <Button size="sm" variant="primary" onClick={() => setDialog("acknowledge")}><CheckCheck /> Acknowledge</Button>}
            {!resolved && <Button size="sm" onClick={() => setDialog("assign")}><UserPlus /> Assign</Button>}
            {!resolved && i.workflow_state !== "investigating" && <Button size="sm" loading={simple.isPending} onClick={() => simple.mutate({ action: "workflow", workflow_state: "investigating" })}><SearchIcon /> Mark under investigation</Button>}
            <Button size="sm" onClick={() => setDialog("ticket")}><Ticket /> Record helpdesk ticket</Button>
            <Button size="sm" onClick={() => setDialog("note")}><MessageSquarePlus /> Add note</Button>
            {!resolved && !activeRisk && <Button size="sm" onClick={() => setDialog("accept_risk")}><ShieldQuestion /> Accept risk</Button>}
            {!resolved && activeRisk && <Button size="sm" onClick={() => simple.mutate({ action: "revoke_risk" })}><ShieldOff /> Revoke accepted risk</Button>}
            {!resolved && i.workflow_state !== "suppressed" && <Button size="sm" onClick={() => setDialog("suppress")}><EyeOff /> Suppress temporarily</Button>}
            {!resolved && can("policies.write") && i.check && <Button size="sm" onClick={() => setDialog("exclude")}><ShieldOff /> Exclude from this check…</Button>}
            {!resolved && canResolve && <Button size="sm" variant="ghost" className="text-crit" onClick={() => setDialog("resolve")}>Administrative resolution…</Button>}
          </div>
        )}
      </header>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="Technical state" description="Determined only by collected data" />
          <div className="p-3.5 space-y-3">
            <div className="flex flex-wrap items-center gap-2"><SeverityBadge severity={i.severity} className="text-sm px-2 py-0.5" /><TechnicalStateTag issue={i} />
              {i.recurrence_count > 0 && <Badge className="bg-warn-soft text-warn">Recurring ×{i.recurrence_count}</Badge>}</div>
            {i.technical_state === "unknown" && <p className="rounded border border-unknown/30 bg-unknown-soft px-2.5 py-1.5 text-sm text-unknown">{i.unknown_reason ?? "Source data is unavailable, so this fault cannot be confirmed as fixed."}</p>}
            {resolved && <p className="rounded border border-ok/30 bg-ok-soft px-2.5 py-1.5 text-sm text-ok">Resolved {formatDateTime(i.resolved_at)} — {titleCase(i.resolution_method ?? "")}{i.resolution_note ? `: ${i.resolution_note}` : ""}</p>}
            <KeyValue items={[
              ["First detected", formatDateTime(i.first_detected_at)],
              ["Current episode opened", <>{formatDateTime(i.opened_at)} <span className="text-fg-subtle">({i.age_days} d)</span></>],
              ["Last detected", <RelativeTime value={i.last_detected_at} />],
              ["Detection count", i.detection_count],
              ["Check", i.check ? <Link to={`/admin/checks/${i.check.id}`} className="text-accent hover:underline">{i.check.name}</Link> : null],
              ["Affected asset", i.asset ? <Link to={`/assets/${i.asset.id}`} className="text-accent hover:underline">{i.asset.display_name}</Link> : null],
              ["Source record", i.record ? <><Link to={`/records/${i.record.id}`} className="text-accent hover:underline">{i.record.name || i.record.source_id}</Link>{i.record.missing_since && <span className="text-warn"> · missing from source since {formatDateTime(i.record.missing_since)}</span>}</> : null],
              ["Source system", i.source_url ? <a href={i.source_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-accent hover:underline">Open in source <ExternalLink className="size-3" /></a> : null],
            ]} />
          </div>
        </Card>
        <Card>
          <CardHeader title="Workflow" description="Human handling — does not change the technical state or severity" />
          <div className="p-3.5 space-y-3">
            <div className="flex flex-wrap items-center gap-2"><Badge tone="accent" className="text-xs px-2 py-0.5">{WORKFLOW_LABELS[i.workflow_state] ?? i.workflow_state}</Badge>
              <span className="text-xs text-fg-muted">Classification: {CLASSIFICATION_LABELS[i.classification] ?? i.classification}</span></div>
            <KeyValue items={[
              ["Assigned engineer", i.assigned_to_name ?? <span className="text-fg-subtle">Unassigned</span>],
              ["Acknowledged", i.acknowledged_at ? formatDateTime(i.acknowledged_at) : <span className={!resolved && i.severity === "critical" ? "text-crit font-medium" : "text-fg-subtle"}>Not acknowledged</span>],
              ["Suppressed until", i.suppressed_until ? formatDateTime(i.suppressed_until) : null],
            ]} />
            <div>
              <h3 className="label mb-1.5">Helpdesk tickets</h3>
              {i.tickets.length === 0 ? <p className="text-sm text-warn">{resolved ? <span className="text-fg-subtle">None recorded</span> : "No helpdesk ticket has been recorded for this issue."}</p> : (
                <ul className="rounded border border-border divide-y text-sm">
                  {i.tickets.map((t: any) => (
                    <li key={t.id} className="flex items-start justify-between gap-2 px-2.5 py-1.5">
                      <div className="min-w-0">
                        {t.url ? <a href={t.url} target="_blank" rel="noreferrer noopener" className="font-medium text-accent hover:underline inline-flex items-center gap-1">{t.number} <ExternalLink className="size-3" /></a> : <span className="font-medium">{t.number}</span>}
                        <div className="text-xs text-fg-muted">Recorded by {t.logged_by_name} · {formatDateTime(t.logged_at)}{t.notes ? ` · ${t.notes}` : ""}</div>
                      </div>
                      {write && <button type="button" aria-label={`Remove ticket ${t.number}`} className="rounded p-0.5 text-fg-subtle hover:bg-muted hover:text-fg" onClick={() => unlink.mutate(t.id)}><X className="size-3.5" /></button>}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            {activeRisk && (
              <div className="rounded border border-info/30 bg-info-soft px-2.5 py-2 text-sm">
                <div className="font-medium text-info">Risk accepted until {formatDateTime(activeRisk.expires_at)}</div>
                <div className="text-xs text-fg-muted mt-0.5">Owner: {activeRisk.owner_name} · {activeRisk.reason}{activeRisk.ticket_number ? ` · ticket ${activeRisk.ticket_number}` : ""}</div>
              </div>
            )}
          </div>
        </Card>
      </div>

      <div className="mt-3 grid gap-3 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
        <Card>
          <CardHeader title="Supporting evidence" description="From the collection that last detected the issue" />
          <div className="p-3.5 space-y-3">
            <KeyValue items={[
              ["Observed value", i.evidence?.value !== undefined && i.evidence?.value !== null ? String(i.evidence.value) : null],
              ["Threshold breached", i.evidence?.threshold !== undefined && i.evidence?.threshold !== null ? String(i.evidence.threshold) : null],
              ["Field", i.evidence?.field ? <span className="font-mono text-xs">{i.evidence.field}</span> : null],
              ["Threshold source", i.evidence?.policy ?? null],
              ["Data collected", i.evidence?.collected_at ? formatDateTime(i.evidence.collected_at) : null],
              ["Collection run", i.evidence?.run_id ? <Link className="font-mono text-xs text-accent hover:underline break-all" to={`/admin/integrations/runs/${i.evidence.run_id}`}>{i.evidence.run_id}</Link> : null],
            ]} />
            {i.check?.remediation && <div><h3 className="label mb-1">Remediation guidance</h3><p className="text-sm whitespace-pre-wrap">{i.check.remediation}</p></div>}
            <details><summary className="cursor-pointer text-xs text-fg-muted hover:text-fg">Raw evidence</summary><JsonView value={i.evidence} className="mt-1.5" /></details>
          </div>
        </Card>
        <Card>
          <Tabs defaultValue="activity">
            <TabsList className="px-3.5 pt-1.5">
              <TabsTrigger value="activity">Activity ({i.activity.length})</TabsTrigger>
              <TabsTrigger value="occurrences">Detection history ({i.occurrences.length})</TabsTrigger>
              <TabsTrigger value="risks">Accepted risks ({i.accepted_risks.length})</TabsTrigger>
            </TabsList>
            <TabsContent value="activity" className="px-3.5 pb-3.5">
              <ol className="relative ml-1.5 border-l border-border space-y-3 pl-4">
                {i.activity.map((a: any) => (
                  <li key={a.id} className="relative text-sm">
                    <span className="absolute -left-[21px] top-1.5 size-2 rounded-full bg-border-strong ring-2 ring-surface" aria-hidden />
                    <div><span className="font-medium">{ACTIVITY_LABELS[a.action] ?? titleCase(a.action.replace("workflow:", "Workflow: "))}</span> <span className="text-fg-muted">by {a.actor_name}</span></div>
                    {activityText(a) && <div className="text-fg-muted whitespace-pre-wrap break-words">{activityText(a)}</div>}
                    <div className="text-xs text-fg-subtle">{formatDateTime(a.at)}</div>
                  </li>
                ))}
              </ol>
            </TabsContent>
            <TabsContent value="occurrences" className="px-3.5 pb-3.5">
              <p className="mb-2 text-xs text-fg-muted">State transitions only. Repeat detections of an unchanged fault increase the detection count ({i.detection_count}) instead of adding rows.</p>
              <table className="w-full text-sm"><thead><tr className="border-b text-left text-xs text-fg-muted [&>th]:py-1.5 [&>th]:font-medium"><th>When</th><th>Event</th><th>Severity</th><th>Detail</th></tr></thead>
                <tbody>{i.occurrences.map((o: any) => (
                  <tr key={o.id} className="border-b last:border-0 align-top [&>td]:py-1.5"><td className="text-xs whitespace-nowrap pr-3">{formatDateTime(o.at)}</td><td>{titleCase(o.event)}</td>
                    <td>{o.severity ? <SeverityBadge severity={o.severity} compact /> : "—"}</td>
                    <td className="text-xs text-fg-muted break-words">{o.evidence?.note ?? o.evidence?.reason ?? (o.evidence?.value !== undefined ? `value ${o.evidence.value}` : "")}</td></tr>
                ))}</tbody></table>
            </TabsContent>
            <TabsContent value="risks" className="px-3.5 pb-3.5">
              {i.accepted_risks.length === 0 ? <p className="text-sm text-fg-muted">No risk acceptance has been recorded for this issue.</p> : (
                <ul className="space-y-2">{i.accepted_risks.map((r: any) => (
                  <li key={r.id} className="rounded border border-border px-2.5 py-2 text-sm">
                    <div className="flex items-center gap-2"><Badge tone={r.status === "active" ? "accent" : "neutral"}>{titleCase(r.status)}</Badge><span className="text-xs text-fg-muted">{formatDateTime(r.starts_at)} → {formatDateTime(r.expires_at)}</span></div>
                    <div className="mt-1">{r.reason}</div><div className="text-xs text-fg-muted">Owner {r.owner_name} · accepted by {r.created_by_name}{r.ticket_number ? ` · ticket ${r.ticket_number}` : ""}</div>
                  </li>
                ))}</ul>
              )}
            </TabsContent>
          </Tabs>
        </Card>
      </div>
      <IssueActionDialog kind={dialog} ids={[id]} onClose={() => setDialog(null)} />
    </>
  );
}
