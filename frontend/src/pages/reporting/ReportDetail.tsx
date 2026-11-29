import { useQuery } from "@tanstack/react-query";
import { Download, FileText, MessageSquarePlus, ShieldAlert, ShieldCheck, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/empty-state";
import { Field, Textarea } from "@/components/ui/input";
import { Card, CardHeader, JsonView, KeyValue, PageHeader, Skeleton } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { AssuranceBadge, CLASSIFICATION_LABELS, SeverityBadge, StatusBadge } from "@/components/ui/status";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, download } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDate, formatDateTime, formatNumber, titleCase } from "@/lib/utils";
import { SimpleTable, useAct } from "../admin/shared";

const REVIEW: Record<string, string> = {
  awaiting_review: "Awaiting review", in_progress: "In progress", completed: "Completed", completed_with_outstanding: "Completed with outstanding issues",
  incomplete_collection_failures: "Incomplete due to collection failures",
};

export function ReportDetail() {
  const { id } = useParams();
  const { can } = useAuth();
  const q = useQuery<any>({ queryKey: ["/reports", id], queryFn: () => api.get(`/reports/${id}`) });
  const [corr, setCorr] = useState(false);
  const [hideAcked, setHideAcked] = useState(true);
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const act = useAct();
  if (q.isLoading) return <div className="space-y-3"><Skeleton className="h-10 w-80" /><Skeleton className="h-24" /><Skeleton className="h-72" /></div>;
  if (q.isError) return <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>;
  const r = q.data;
  const p = r.payload ?? {};
  const sm = p.summary ?? {};
  const h = sm.health ?? {};
  const iss = sm.issues ?? {};
  // older snapshots have no explicit flag: any workflow state past "new" implies it was acknowledged or picked up
  const isAcked = (i: any) => i.technical_state !== "resolved" && (i.acknowledged ?? i.workflow_state !== "new");
  const ackedCount = (p.issues ?? []).filter(isAcked).length;
  const shownIssues = (p.issues ?? []).filter((i: any) => !hideAcked || !isAcked(i));
  const checks: any[] = p.checks ?? [];
  const attention = checks.filter((c) => !["healthy", "not_applicable"].includes(c.state));
  const dl = (path: string, params: Record<string, unknown>, name: string) => act.run(() => download(path, params, name));
  const addCorrection = async () => {
    const ok = await act.run(() => api.post(`/reports/${id}/corrections`, { reason, correction: { note } }), "Correction recorded beside the snapshot", ["/reports"]);
    if (ok) { setCorr(false); setReason(""); setNote(""); }
  };
  return (
    <>
      <PageHeader title={`Daily report — ${formatDate(r.operational_date)}`}
        description={<>Frozen at {formatDateTime(r.cutoff_at)} by {r.generated_by}. <Link className="text-accent hover:underline" to="/reports/daily">All reports</Link></>}
        actions={<>
          <Button onClick={() => dl(`/reports/${id}/pdf`, {}, `opsiq-daily-report-${r.operational_date}.pdf`)}><FileText />PDF</Button>
          {(["checks", "issues", "assurance", "collection_exceptions"] as const).map((s) => (
            <Button key={s} onClick={() => dl(`/reports/${id}/csv`, { section: s }, `opsiq-${s}-${r.operational_date}.csv`)}><Download />{titleCase(s)} CSV</Button>
          ))}
        </>} />

      {p.notice && (
        <div role="alert" className="mb-3 flex items-start gap-2.5 rounded-md border border-warn/40 bg-warn-soft px-3.5 py-2.5 text-sm">
          <TriangleAlert className="size-4 mt-0.5 text-warn shrink-0" aria-hidden />
          <div><p className="font-semibold text-warn">Data warning</p><p>{p.notice}</p></div>
        </div>
      )}

      <div className={`mb-3 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border px-3.5 py-2 text-xs ${r.integrity_ok ? "border-border bg-surface" : "border-crit/40 bg-crit-soft"}`}>
        {r.integrity_ok
          ? <span className="inline-flex items-center gap-1.5 font-medium text-ok"><ShieldCheck className="size-4" aria-hidden />Integrity verified — the stored snapshot matches its hash</span>
          : <span className="inline-flex items-center gap-1.5 font-medium text-crit" role="alert"><ShieldAlert className="size-4" aria-hidden />Integrity check FAILED — this snapshot does not match its recorded hash</span>}
        <span className="text-fg-muted">SHA-256 <code className="font-mono break-all">{r.sha256}</code></span>
        {r.prev_sha256 && <span className="text-fg-subtle">chained to <code className="font-mono">{r.prev_sha256.slice(0, 16)}…</code></span>}
      </div>

      <div className="grid gap-2.5 grid-cols-2 md:grid-cols-4 xl:grid-cols-8 mb-3">
        <StatTile label="Infrastructure health" value={<StatusBadge state={h.state ?? "unknown"} />} sub={h.pass_rate?.pct != null ? `${h.pass_rate.pct}% of ${h.pass_rate.assessed} assessed checks pass` : "No assessed checks"} />
        <StatTile label="Data assurance" value={<AssuranceBadge status={sm.assurance?.status ?? "not_collected"} short />} sub={sm.assurance?.completeness?.pct != null ? `${sm.assurance.completeness.pct}% of sources usable` : undefined} />
        <StatTile label="Critical issues" value={formatNumber(iss.critical)} tone={iss.critical ? "crit" : "default"} />
        <StatTile label="Warning issues" value={formatNumber(iss.warning)} tone={iss.warning ? "warn" : "default"} />
        <StatTile label="New today" value={formatNumber(iss.new_today)} />
        <StatTile label="Recurring" value={formatNumber(iss.recurring)} />
        <StatTile label="Resolved today" value={formatNumber(iss.resolved_today)} />
        <StatTile label="Without ticket" value={formatNumber(iss.without_ticket)} sub={`${formatNumber(iss.accepted_risk)} accepted risk`} />
      </div>

      <Card className="mb-3">
        <CardHeader title="Checks at the cutoff" description={h.method} />
        <div className="flex flex-wrap gap-x-6 gap-y-1 px-3.5 py-2.5 text-sm">
          {["healthy", "warning", "critical", "unknown", "stale", "not_applicable"].map((s) => (
            <span key={s} className="inline-flex items-center gap-2"><StatusBadge state={s} /><span className="tabular font-medium">{formatNumber(h.checks?.[s] ?? 0)}</span></span>
          ))}
        </div>
      </Card>

      <Tabs defaultValue="areas">
        <TabsList className="overflow-x-auto">
          <TabsTrigger value="areas">Operational areas</TabsTrigger>
          <TabsTrigger value="exceptions">Collection exceptions ({(p.collection_exceptions ?? []).length})</TabsTrigger>
          <TabsTrigger value="assurance">Assurance ({(p.assurance ?? []).length})</TabsTrigger>
          <TabsTrigger value="checks">Checks needing attention ({attention.length})</TabsTrigger>
          <TabsTrigger value="issues">Issues ({shownIssues.length})</TabsTrigger>
          <TabsTrigger value="review">Review &amp; corrections</TabsTrigger>
        </TabsList>
        <TabsContent value="areas"><Card>
          <SimpleTable<any> rows={Object.values(sm.sections ?? {}).filter((s: any) => s.configured)} rowKey={(s) => s.label} empty="No integrations were configured at the cutoff."
            cols={[
              { header: "Area", cell: (s) => <span className="font-medium">{s.label}</span> },
              { header: "State", cell: (s) => <StatusBadge state={s.state} /> },
              { header: "Check pass rate", align: "right", cell: (s) => s.pass_rate.pct == null ? "n/a" : `${s.pass_rate.pct}% of ${s.pass_rate.assessed}` },
              { header: "Not assessed", align: "right", cell: (s) => <span className={s.pass_rate.not_assessed ? "text-stale font-medium" : ""}>{s.pass_rate.not_assessed}</span> },
              { header: "Open issues", align: "right", cell: (s) => s.open_issues },
              { header: "Data assurance", cell: (s) => <AssuranceBadge status={s.assurance_status} /> },
            ]} />
          <div className="border-t px-3.5 py-2 text-xs text-fg-muted">
            Inventory changes in the preceding 24 h: {Object.entries(sm.inventory_changes_24h ?? {}).map(([k, v]) => `${v} ${k}`).join(", ") || "none recorded"} · {formatNumber(sm.assets?.total)} managed assets · {formatNumber(sm.exclusions_active)} active exclusions
          </div>
        </Card></TabsContent>
        <TabsContent value="exceptions"><Card>
          <SimpleTable<any> rows={p.collection_exceptions ?? []} rowKey={(x, i) => `${x.instance_id}-${x.category}-${i}`} empty="Every scheduled data source had a usable, current collection at the cutoff."
            cols={[
              { header: "Instance", cell: (x) => <span className="font-medium">{x.instance}</span> }, { header: "Category", cell: (x) => x.category },
              { header: "Status", cell: (x) => <AssuranceBadge status={x.status} /> },
              { header: "Detail", cell: (x) => <span className="text-xs text-fg-muted">{(x.exceptions ?? []).map((e: any) => e.message).join("; ") || "—"}</span> },
            ]} />
        </Card></TabsContent>
        <TabsContent value="assurance"><Card>
          <SimpleTable<any> rows={p.assurance ?? []} rowKey={(x, i) => `${x.instance_id}-${x.category}-${i}`} empty="No collections had been attempted at the cutoff."
            cols={[
              { header: "Instance", cell: (x) => <span className="font-medium">{x.instance}</span> }, { header: "Category", cell: (x) => x.category },
              { header: "Status", cell: (x) => <AssuranceBadge status={x.status} short /> },
              { header: "Expected", align: "right", cell: (x) => x.expected == null ? "—" : <>{formatNumber(x.expected)} <span className="text-fg-subtle text-xs">({x.expected_basis})</span></> },
              { header: "Received", align: "right", cell: (x) => formatNumber(x.received) }, { header: "Persisted", align: "right", cell: (x) => formatNumber(x.persisted) },
              { header: "Evaluated", align: "right", cell: (x) => formatNumber(x.evaluated) }, { header: "Excluded", align: "right", cell: (x) => formatNumber(x.excluded) },
              { header: "Change", align: "right", cell: (x) => x.pct_change == null ? "—" : `${x.pct_change > 0 ? "+" : ""}${x.pct_change}%` },
              { header: "Last success", cell: (x) => formatDateTime(x.last_success_at) },
            ]} />
        </Card></TabsContent>
        <TabsContent value="checks"><Card>
          <SimpleTable<any> rows={attention} rowKey={(c, i) => `${c.check_key}-${c.instance}-${i}`} empty={checks.length ? "Every check was healthy or not applicable at the cutoff." : "No checks had been evaluated at the cutoff."}
            cols={[
              { header: "Check", cell: (c) => <><span className="font-medium">{c.check}</span><span className="block text-xs text-fg-subtle">{c.group} · v{c.check_version}</span></> },
              { header: "Instance", cell: (c) => c.instance }, { header: "State", cell: (c) => <StatusBadge state={c.state} /> },
              { header: "Affected / assessed", align: "right", cell: (c) => `${c.affected} / ${c.assessed}` },
              { header: "Thresholds in effect", cell: (c) => <span className="text-xs text-fg-muted">warn {String(c.thresholds?.warning ?? "—")} · crit {String(c.thresholds?.critical ?? "—")}</span> },
              { header: "Detail", cell: (c) => <span className="text-xs text-fg-muted">{c.explanation || "—"}</span> },
            ]} />
        </Card></TabsContent>
        <TabsContent value="issues"><Card>
          <div className="flex items-center justify-between gap-3 border-b border-border px-3.5 py-2 text-xs text-fg-muted">
            <span>{hideAcked ? `Issues already acknowledged at the time of the report are left out (${ackedCount}).` : "Showing every issue in the report, including acknowledged ones."} The report itself and its exports always contain all of them.</span>
            {ackedCount > 0 && <Button size="sm" onClick={() => setHideAcked(!hideAcked)}>{hideAcked ? "Show acknowledged" : "Hide acknowledged"}</Button>}
          </div>
          <SimpleTable<any> rows={shownIssues} rowKey={(i) => i.ref} empty={ackedCount && hideAcked ? "Every issue in this report had been acknowledged." : "No issues were open or resolved on this operational day."}
            cols={[
              { header: "Ref", cell: (i) => <code className="font-mono text-xs">{i.ref}</code> }, { header: "Severity", cell: (i) => <SeverityBadge severity={i.severity} /> },
              { header: "Classification", cell: (i) => CLASSIFICATION_LABELS[i.classification] ?? titleCase(i.classification) },
              { header: "Title", cell: (i) => i.title }, { header: "Instance", cell: (i) => i.instance },
              { header: "First detected", cell: (i) => formatDateTime(i.first_detected_at) },
              { header: "Tickets", cell: (i) => i.tickets?.length ? i.tickets.join(", ") : <span className="text-fg-subtle">none</span> },
            ]} />
          <p className="border-t px-3.5 py-2 text-xs text-fg-subtle">These rows are the snapshot. For the current state of an issue, search its reference in Issues &amp; Alerts.</p>
        </Card></TabsContent>
        <TabsContent value="review">
          <div className="grid gap-3 lg:grid-cols-2">
            <Card>
              <CardHeader title="Engineer review" description="Recorded after the snapshot. Signing off never alters the snapshot, issues or health." />
              <div className="p-3.5">
                {r.review ? (
                  <KeyValue items={[
                    ["State", REVIEW[r.review.state] ?? r.review.state], ["Reviewer", r.review.reviewer_name], ["Started", formatDateTime(r.review.started_at)],
                    ["Signed off", formatDateTime(r.review.completed_at)], ["Outstanding issues", r.review.summary?.outstanding_issues],
                    ["With ticket / without", r.review.summary ? `${r.review.summary.issues_with_ticket ?? "—"} / ${r.review.summary.issues_without_ticket ?? "—"}` : null],
                    ["Accepted risks", r.review.summary?.accepted_risks], ["Assurance exceptions", r.review.summary?.data_assurance_exceptions?.length],
                    ["Notes", r.review.notes ? <span className="whitespace-pre-wrap">{r.review.notes}</span> : null],
                  ]} />
                ) : <p className="text-sm text-fg-muted">No review has been recorded for this operational day.</p>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Corrections" description="Authorised corrections are stored beside the snapshot and audited. The original evidence is never overwritten."
                actions={can("reports.manage") && <Button size="sm" onClick={() => setCorr(true)}><MessageSquarePlus />Add correction</Button>} />
              {(r.corrections ?? []).length === 0 ? <p className="p-3.5 text-sm text-fg-muted">No corrections have been recorded.</p> : (
                <ul className="divide-y">
                  {r.corrections.map((c: any) => (
                    <li key={c.id} className="px-3.5 py-2.5 text-sm">
                      <div className="flex justify-between gap-3"><span className="font-medium">{c.reason}</span><span className="text-xs text-fg-subtle whitespace-nowrap">{c.actor_name} · {formatDateTime(c.created_at)}</span></div>
                      {c.correction?.note && Object.keys(c.correction).length === 1 ? <p className="mt-1 text-fg-muted whitespace-pre-wrap">{c.correction.note}</p> : <JsonView value={c.correction} className="mt-1.5" />}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </TabsContent>
      </Tabs>

      <Dialog open={corr} onOpenChange={setCorr} title="Add correction" description="Annotates this snapshot. The original payload and hash stay unchanged; this action is audited."
        footer={<><Button onClick={() => setCorr(false)}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={reason.trim().length < 5 || !note.trim()} onClick={addCorrection}>Record correction</Button></>}>
        <div className="space-y-3">
          <Field label="Reason" required hint="Why the snapshot needs a correction (minimum 5 characters)">{(i) => <Textarea id={i} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
          <Field label="Correction" required hint="What the correct information is">{(i) => <Textarea id={i} value={note} onChange={(e) => setNote(e.target.value)} />}</Field>
        </div>
      </Dialog>
    </>
  );
}
