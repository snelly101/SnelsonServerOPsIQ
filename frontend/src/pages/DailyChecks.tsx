import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, CalendarDays, ClipboardCheck, Lock, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog, Sheet } from "@/components/ui/dialog";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Badge, Card, ErrorNote, JsonView, KeyValue, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { CHECK_STATES, MaintenanceBadge, SeverityBadge, StatusBadge } from "@/components/ui/status";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames, useSummary } from "@/lib/queries";
import { cn, formatDate, formatDateTime, titleCase } from "@/lib/utils";

interface CheckItem {
  check_id?: string; check_key: string; check: string; description?: string; group: string; integration_type: string; instance: string; instance_id?: string;
  state: string; previous_state: string | null; state_since?: string; assessed: number; affected: number; excluded: number; unknown?: number;
  in_maintenance: boolean; evaluated_at: string; last_valid_at: string | null; evidence: Record<string, any>; remediation?: string; origin?: string;
  issues: { id: string; ref: string; title: string; severity: string; workflow_state: string; tickets: string[]; acknowledged?: boolean }[]; issue_count: number; tickets: string[];
  /** Issues on this check nobody has acknowledged. Absent on frozen past-day snapshots. */
  unacknowledged_count?: number;
  thresholds?: Record<string, any>; check_version?: number;
}
interface DailyResponse {
  operational_date: string; is_today: boolean; source: "live" | "snapshot" | "none"; items: CheckItem[]; counts: Record<string, number>;
  snapshot: { id: string; cutoff_at: string; sha256: string } | null; review: Record<string, any>;
}

const REVIEW_LABELS: Record<string, { label: string; cls: string }> = {
  awaiting_review: { label: "Awaiting review", cls: "bg-unknown-soft text-unknown" },
  in_progress: { label: "Review in progress", cls: "bg-info-soft text-info" },
  completed: { label: "Completed", cls: "bg-ok-soft text-ok" },
  completed_with_outstanding: { label: "Completed with outstanding issues", cls: "bg-warn-soft text-warn" },
  incomplete_collection_failures: { label: "Incomplete due to collection failures", cls: "bg-crit-soft text-crit" },
};
const STATE_KEYS = ["critical", "warning", "unknown", "stale", "healthy", "not_applicable"];
const RANK: Record<string, number> = { critical: 0, warning: 1, stale: 2, unknown: 3, healthy: 4, not_applicable: 5 };

function ReviewDialog({ open, onClose, review }: { open: boolean; onClose: () => void; review: Record<string, any> }) {
  const qc = useQueryClient();
  const toast = useToast();
  const summary = useSummary();
  const [notes, setNotes] = useState("");
  const m = useMutation({
    mutationFn: () => api.post("/daily/review/complete", { notes }),
    onSuccess: (r: any) => {
      qc.invalidateQueries({ queryKey: ["/daily/checks"] });
      toast.success(`Daily review signed off: ${REVIEW_LABELS[r.state]?.label ?? r.state}`);
      onClose();
    },
  });
  const s = summary.data;
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()} title="Sign off daily review" size="lg"
      description="Records that you have reviewed today's checks. Signing off does not resolve any issue or change any health result."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={m.isPending} onClick={() => m.mutate()}><ClipboardCheck /> Sign off</Button></>}>
      <div className="space-y-3">
        {s ? (
          <div className="rounded border border-border p-3">
            <p className="label mb-2">Recorded with the sign-off (current position)</p>
            <KeyValue columns={2} items={[
              ["Infrastructure health", <StatusBadge state={s.health.state} />],
              ["Data assurance", s.assurance.label],
              ["Outstanding issues", `${s.issues.open + s.issues.unknown_state} (${s.issues.critical} critical)`],
              ["With ticket reference", s.issues.with_ticket],
              ["Without ticket reference", <span className={s.issues.without_ticket ? "text-warn font-medium" : ""}>{s.issues.without_ticket}</span>],
              ["Accepted risks", s.issues.accepted_risk],
              ["Data sources stale / failed", <span className={s.assurance.stale_sources ? "text-crit font-medium" : ""}>{s.assurance.stale_sources}</span>],
            ]} />
            {s.assurance.stale_sources > 0 && <p className="mt-2 text-xs text-crit">Some data could not be collected. The review will be recorded as “Incomplete due to collection failures”.</p>}
          </div>
        ) : <Skeleton className="h-28" />}
        {review.started_at && <p className="text-xs text-fg-muted">Review started {formatDateTime(review.started_at)} by {review.reviewer_name}.</p>}
        <Field label="Review notes" hint="Stored permanently with the sign-off.">{(id) => <Textarea id={id} value={notes} onChange={(e) => setNotes(e.target.value)} rows={4} maxLength={20000} />}</Field>
        <ErrorNote error={m.error} />
      </div>
    </Dialog>
  );
}

function EvidencePanel({ item, onClose, live }: { item: CheckItem | null; onClose: () => void; live: boolean }) {
  // acknowledged issues (and the records they are about) are left out until asked for
  const [showAck, setShowAck] = useState(false);
  if (!item) return null;
  const ev = item.evidence ?? {};
  const th = ev.thresholds ?? item.thresholds;
  const unackCount = item.unacknowledged_count ?? item.issue_count;
  const ackCount = item.issue_count - unackCount;
  const relIssues = item.issues.filter((x) => showAck || !x.acknowledged);
  const samples: any[] = (Array.isArray(ev.samples) ? ev.samples : []).filter((x: any) => showAck || !x.acknowledged);
  return (
    <Sheet open onOpenChange={(o) => !o && onClose()} title={item.check} subtitle={<>{item.instance} · <span className="font-mono">{item.check_key}</span></>}>
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge state={item.state} />
          {item.in_maintenance && <MaintenanceBadge />}
          {item.origin === "native" && <Badge tone="outline" title="Reported by the source platform's own alerting">Vendor-native alert</Badge>}
          {item.origin === "opsiq" && <Badge tone="outline" title="Calculated by S.A.M. from collected data">Calculated by S.A.M.</Badge>}
        </div>
        {item.description && <p className="text-sm text-fg-muted">{item.description}</p>}
        {ev.explanation && (
          <div className={cn("rounded border px-3 py-2 text-sm", ["unknown", "stale"].includes(item.state) ? "border-stale/30 bg-stale-soft text-stale" : "border-border bg-muted/40")}>
            {ev.explanation}
          </div>
        )}
        <KeyValue items={[
          ["Result", <>{item.previous_state ? <><StatusBadge state={item.previous_state} /> <ArrowRight className="inline size-3 mx-1 text-fg-subtle" aria-label="changed to" /> </> : null}<StatusBadge state={item.state} /></>],
          ["In this state since", item.state_since ? formatDateTime(item.state_since) : null],
          ["Assets assessed", item.assessed],
          ["Assets affected", ackCount > 0 ? <>{item.affected - ackCount} <span className="text-fg-muted">not acknowledged · {ackCount} acknowledged</span></> : item.affected],
          ["Excluded by policy", item.excluded],
          ["Could not be evaluated", item.unknown ?? null],
          ["Last evaluated", formatDateTime(item.evaluated_at)],
          ["Last successful evaluation", item.last_valid_at ? formatDateTime(item.last_valid_at) : <span className="text-stale">never on complete, current data</span>],
          ["Data last collected", ev.last_collection_at ? formatDateTime(ev.last_collection_at) : null],
          ["Evaluated field", ev.field ? <span className="font-mono text-xs">{ev.field}{ev.operator ? ` (${ev.operator})` : ""}</span> : null],
          ["Thresholds", th ? `warning ${th.warning ?? "—"} · critical ${th.critical ?? "—"}` : null],
          ["Definition version", item.check_version ?? null],
        ]} />
        {ackCount > 0 && (
          <div className="flex items-center justify-between gap-3 rounded border border-border bg-muted/40 px-3 py-1.5 text-xs text-fg-muted">
            <span>{showAck ? "Showing acknowledged issues too." : `${ackCount} acknowledged issue${ackCount === 1 ? " is" : "s are"} left out below.`} The check's result is unchanged.</span>
            <Button size="sm" onClick={() => setShowAck(!showAck)}>{showAck ? "Hide acknowledged" : "Show acknowledged"}</Button>
          </div>
        )}
        {samples.length > 0 && (
          <div>
            <h3 className="label mb-1.5">Affected records ({samples.length}{ev.samples.length >= 25 ? "+" : ""})</h3>
            <ul className="rounded border border-border divide-y text-sm">
              {samples.map((s: any) => (
                <li key={s.record_id} className="flex items-center justify-between gap-2 px-2.5 py-1.5">
                  <Link to={`/records/${s.record_id}`} className="truncate hover:underline">{s.name || `Record ${s.record_id}`}</Link>
                  <span className="flex items-center gap-2 shrink-0">{s.value !== undefined && s.value !== null && <span className="tabular text-xs text-fg-muted">{String(s.value)}</span>}<SeverityBadge severity={s.severity} compact /></span>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div>
          <h3 className="label mb-1.5">Related issues ({showAck ? item.issue_count : unackCount})</h3>
          {!live ? <p className="text-xs text-fg-muted">Issue links are not part of the frozen snapshot. See the day's report for the issue list at the cutoff.</p>
            : relIssues.length === 0 ? <p className="text-xs text-fg-muted">{ackCount > 0 ? "Every open issue from this check has been acknowledged." : "No open issues from this check."}</p> : (
              <ul className="rounded border border-border divide-y text-sm">
                {relIssues.map((i) => (
                  <li key={i.id} className="px-2.5 py-1.5">
                    <Link to={`/issues/${i.id}`} className="flex items-center gap-2 hover:underline min-w-0">
                      <SeverityBadge severity={i.severity} compact /><span className="text-xs text-fg-muted tabular shrink-0">{i.ref}</span><span className="truncate">{i.title}</span>
                    </Link>
                    <div className="mt-0.5 text-xs text-fg-muted">{i.acknowledged ? "Acknowledged · " : ""}{titleCase(i.workflow_state)} · {i.tickets.length ? `Tickets: ${i.tickets.join(", ")}` : <span className="text-warn">no helpdesk ticket</span>}</div>
                  </li>
                ))}
              </ul>
            )}
          {live && unackCount > relIssues.filter((x) => !x.acknowledged).length && item.check_id && <Link to={`/issues?state=active&acknowledged=false&check_id=${item.check_id}`} className="mt-1.5 inline-block text-xs text-accent hover:underline">View all {unackCount} issues</Link>}
        </div>
        {item.remediation && <div><h3 className="label mb-1">Remediation guidance</h3><p className="text-sm whitespace-pre-wrap">{item.remediation}</p></div>}
        <details>
          <summary className="cursor-pointer text-xs text-fg-muted hover:text-fg">Raw evidence</summary>
          <JsonView value={ev} className="mt-1.5" />
        </details>
      </div>
    </Sheet>
  );
}

export function DailyChecks() {
  const { can } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const names = useIntegrationNames();
  const [sp, setSp] = useSearchParams();
  const day = sp.get("day") ?? "";
  const stateFilter = (sp.get("state") ?? "").split(",").filter(Boolean);
  const integration = (sp.get("integration") ?? "").split(",").filter(Boolean);
  const text = sp.get("q") ?? "";
  const set = (k: string, v: string) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v); else n.delete(k);
    setSp(n, { replace: true });
  };
  const q = useQuery<DailyResponse>({ queryKey: ["/daily/checks", day], queryFn: () => api.get("/daily/checks", { day: day || undefined }), refetchInterval: day ? false : 60_000 });
  const [open, setOpen] = useState<CheckItem | null>(null);
  const [reviewOpen, setReviewOpen] = useState(false);
  const start = useMutation({
    mutationFn: () => api.post("/daily/review/start"),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["/daily/checks"] }); toast.success("Daily review started"); },
    onError: (e: Error) => toast.error(e.message),
  });

  const data = q.data;
  // By default a failing check whose every issue has been acknowledged is left out: someone is
  // already dealing with it. Its technical result is unchanged and it is one click away.
  const showAcked = sp.get("acknowledged") === "show";
  // affected count in the list follows the same rule: acknowledged ones are left out unless shown
  const rowAffected = (i: CheckItem) => (showAcked || i.unacknowledged_count === undefined ? i.affected : Math.max(0, i.affected - (i.issue_count - i.unacknowledged_count)));
  const fullyAcked = (i: CheckItem) => (i.state === "warning" || i.state === "critical") && i.issue_count > 0 && i.unacknowledged_count === 0;
  const base = useMemo(() => (data?.items ?? []).filter((i) => showAcked || !fullyAcked(i)), [data, showAcked]); // eslint-disable-line react-hooks/exhaustive-deps
  const hiddenAcked = (data?.items ?? []).length - base.length;
  const counts = useMemo(() => base.reduce<Record<string, number>>((m, i) => { m[i.state] = (m[i.state] ?? 0) + 1; return m; }, {}), [base]);
  const items = useMemo(() => {
    const t = text.toLowerCase();
    return base.filter((i) =>
      (stateFilter.length === 0 || stateFilter.includes(i.state)) && (integration.length === 0 || integration.includes(i.integration_type)) &&
      (!t || `${i.check} ${i.instance} ${i.group} ${i.check_key}`.toLowerCase().includes(t)));
  }, [base, stateFilter.join(), integration.join(), text]); // eslint-disable-line react-hooks/exhaustive-deps
  const groups = useMemo(() => {
    const m = new Map<string, Map<string, CheckItem[]>>();
    for (const i of items) {
      const g = m.get(i.integration_type) ?? new Map();
      g.set(i.group, [...(g.get(i.group) ?? []), i]);
      m.set(i.integration_type, g);
    }
    return [...m.entries()].sort((a, b) => (names[a[0]] ?? a[0]).localeCompare(names[b[0]] ?? b[0]));
  }, [items, names]);
  const types = useMemo(() => [...new Set((data?.items ?? []).map((i) => i.integration_type))].sort(), [data]);
  const review = data?.review ?? {};
  const rl = REVIEW_LABELS[review.state] ?? REVIEW_LABELS.awaiting_review;
  const signedOff = Boolean(review.completed_at);
  const today = new Date().toISOString().slice(0, 10);

  return (
    <>
      <PageHeader title="Daily Checks"
        description="The morning checklist: every enabled check, grouped by platform. A check is only healthy when current, complete data supports it."
        actions={
          <>
            <label className="flex items-center gap-1.5 text-xs text-fg-muted"><CalendarDays className="size-3.5" aria-hidden /><span className="sr-only">Operational day</span>
              <Input type="date" className="h-7 w-auto text-xs" value={day || data?.operational_date || ""} max={today} onChange={(e) => set("day", e.target.value === today ? "" : e.target.value)} />
            </label>
            {day && <Button size="sm" onClick={() => set("day", "")}>Today</Button>}
            {data?.is_today && can("reviews.write") && !signedOff && (
              review.state === "in_progress"
                ? <Button variant="primary" size="sm" onClick={() => setReviewOpen(true)}><ClipboardCheck /> Sign off review</Button>
                : <><Button size="sm" loading={start.isPending} onClick={() => start.mutate()}>Start review</Button><Button variant="primary" size="sm" onClick={() => setReviewOpen(true)}><ClipboardCheck /> Sign off</Button></>
            )}
          </>
        } />

      {q.isLoading ? <div className="space-y-3"><Skeleton className="h-14" /><Skeleton className="h-64" /></div>
        : q.isError || !data ? <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>
        : (
          <>
            <Card className="mb-3 px-3.5 py-2.5 flex flex-wrap items-center gap-x-5 gap-y-2">
              <div className="flex items-center gap-2 text-sm">
                <span className="text-fg-muted">Review for {formatDate(data.operational_date)}:</span>
                <span className={cn("inline-flex items-center rounded px-1.5 py-px text-xs font-medium", rl.cls)}>{rl.label}</span>
              </div>
              {signedOff && <span className="text-xs text-fg-muted">Signed off by {review.reviewer_name} at {formatDateTime(review.completed_at)}
                {review.summary?.outstanding_issues !== undefined && <> · {review.summary.outstanding_issues} outstanding · {review.summary.issues_without_ticket} without ticket · {review.summary.accepted_risks} accepted risks · {review.summary.data_assurance_exceptions?.length ?? 0} data exceptions</>}</span>}
              {signedOff && review.notes && <span className="text-xs text-fg-muted basis-full">Notes: {review.notes}</span>}
              {data.source === "snapshot" && data.snapshot && (
                <span className="flex items-center gap-1.5 text-xs text-fg-muted">
                  <Lock className="size-3.5" aria-hidden /> Frozen snapshot from {formatDateTime(data.snapshot.cutoff_at)} · <span className="font-mono">{data.snapshot.sha256.slice(0, 12)}…</span> ·
                  <Link to={`/reports/daily/${data.snapshot.id}`} className="text-accent hover:underline">Open report</Link>
                </span>
              )}
              {data.source === "live" && <span className="text-xs text-fg-muted">Live results · refreshed <RelativeTime value={new Date(q.dataUpdatedAt).toISOString()} /></span>}
            </Card>

            <div className="mb-3 flex flex-wrap items-center gap-2">
              <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter by result">
                {STATE_KEYS.map((k) => {
                  const active = stateFilter.includes(k);
                  const d = CHECK_STATES[k];
                  return (
                    <button key={k} type="button" aria-pressed={active}
                      onClick={() => set("state", active ? stateFilter.filter((s) => s !== k).join(",") : [...stateFilter, k].join(","))}
                      className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium", active ? "border-accent bg-accent-soft text-accent" : "border-border text-fg-muted hover:bg-muted")}>
                      <d.icon className="size-3.5" aria-hidden />{d.label}<span className="tabular opacity-80">{counts[k] ?? 0}</span>
                    </button>
                  );
                })}
              </div>
              {(hiddenAcked > 0 || showAcked) && (
                <button type="button" aria-pressed={showAcked} onClick={() => set("acknowledged", showAcked ? "" : "show")}
                  className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium", showAcked ? "border-accent bg-accent-soft text-accent" : "border-border text-fg-muted hover:bg-muted")}
                  title="Failing checks whose every issue has been acknowledged. Their result is unchanged; they are only left out of this list by default.">
                  {showAcked ? "Showing acknowledged" : `${hiddenAcked} acknowledged hidden · show`}
                </button>
              )}
              <Select aria-label="Integration" className="h-7 w-auto text-xs" value={integration.length === 1 ? integration[0] : ""} onChange={(e) => set("integration", e.target.value)}>
                <option value="">{integration.length > 1 ? "Multiple integrations" : "All integrations"}</option>
                {types.map((t) => <option key={t} value={t}>{names[t] ?? t}</option>)}
              </Select>
              <div className="relative">
                <Search className="absolute left-2 top-1/2 -translate-y-1/2 size-3.5 text-fg-subtle" aria-hidden />
                <Input aria-label="Search checks" placeholder="Search checks…" className="h-7 w-48 pl-7 text-xs" value={text} onChange={(e) => set("q", e.target.value)} />
              </div>
              {(stateFilter.length > 0 || integration.length > 0 || text) && <Button variant="ghost" size="sm" onClick={() => { const n = new URLSearchParams(); if (day) n.set("day", day); setSp(n, { replace: true }); }}>Clear</Button>}
            </div>

            {data.source === "none" ? (
              <Card><EmptyState variant="no-records" title={`No report snapshot exists for ${formatDate(data.operational_date)}`}>
                Past days are shown only from the snapshot frozen at the daily reporting cutoff; they are never recomputed from today's data.
              </EmptyState></Card>
            ) : data.items.length === 0 ? (
              <Card><EmptyState variant="no-records" title="No checks have been evaluated yet">
                Checks appear after an integration has been configured and its first collection has run. Until then S.A.M. makes no statement about health.
              </EmptyState></Card>
            ) : items.length === 0 ? (
              <Card><EmptyState variant="no-match" /></Card>
            ) : (
              <div className="space-y-3">
                {groups.map(([type, byGroup]) => {
                  const all = [...byGroup.values()].flat();
                  const worst = all.reduce((w, i) => (RANK[i.state] < RANK[w] ? i.state : w), "not_applicable");
                  return (
                    <Card key={type}>
                      <div className="flex items-center justify-between gap-3 px-3.5 py-2 border-b">
                        <h2 className="text-sm font-semibold">{names[type] ?? type}</h2>
                        <div className="flex items-center gap-2"><span className="text-xs text-fg-muted tabular">{all.length} check{all.length === 1 ? "" : "s"}</span><StatusBadge state={worst} /></div>
                      </div>
                      <div className="overflow-x-auto">
                        <table className="w-full min-w-[980px] table-fixed text-sm">
                          <colgroup><col className="w-[140px]" /><col /><col className="w-[210px]" /><col className="w-[130px]" /><col className="w-[100px]" /><col className="w-[120px]" /><col className="w-[190px]" /><col className="w-[130px]" /></colgroup>
                          <thead className="sr-only"><tr><th>Result</th><th>Check</th><th>Instance</th><th>Affected of assessed</th><th>Previous result</th><th>Last successful evaluation</th><th>Issues</th><th>Tickets</th></tr></thead>
                          <tbody>
                            {[...byGroup.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([group, rows]) => (
                              <GroupRows rowAffected={rowAffected} key={group} group={group} rows={rows} onOpen={setOpen} />
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </Card>
                  );
                })}
              </div>
            )}
          </>
        )}
      <EvidencePanel item={open} onClose={() => setOpen(null)} live={data?.source === "live"} />
      <ReviewDialog open={reviewOpen} onClose={() => setReviewOpen(false)} review={review} />
    </>
  );
}

function GroupRows({ group, rows, onOpen, rowAffected }: { group: string; rows: CheckItem[]; onOpen: (i: CheckItem) => void; rowAffected: (i: CheckItem) => number }) {
  const sorted = [...rows].sort((a, b) => RANK[a.state] - RANK[b.state] || a.check.localeCompare(b.check) || a.instance.localeCompare(b.instance));
  return (
    <>
      <tr className="bg-muted/40 border-b"><th colSpan={8} scope="colgroup" className="px-3.5 py-1 text-left label">{group}</th></tr>
      {sorted.map((i) => (
        <tr key={`${i.check_key}:${i.instance}`} className="border-b last:border-0 hover:bg-muted/40 cursor-pointer" onClick={(e) => { if (!(e.target as HTMLElement).closest("a")) onOpen(i); }}>
          <td className="pl-3.5 pr-2 py-1.5 w-[130px] whitespace-nowrap"><StatusBadge state={i.state} /></td>
          <td className="px-2 py-1.5 truncate">
            <button type="button" className="text-left font-medium hover:underline" onClick={() => onOpen(i)} aria-label={`${i.check}: show evidence`}>{i.check}</button>
            {i.in_maintenance && <span className="ml-2"><MaintenanceBadge /></span>}
            {["unknown", "stale"].includes(i.state) && i.evidence?.explanation && <div className="text-xs text-stale truncate max-w-xl">{i.evidence.explanation}</div>}
          </td>
          <td className="px-2 py-1.5 text-xs text-fg-muted truncate" title={i.instance}>{i.instance}</td>
          <td className="px-2 py-1.5 text-xs tabular whitespace-nowrap text-right"><span className={rowAffected(i) ? "font-semibold text-fg" : "text-fg-muted"} title={i.affected !== rowAffected(i) ? `${i.affected - rowAffected(i)} more acknowledged` : undefined}>{rowAffected(i)}</span><span className="text-fg-subtle"> / {i.assessed} affected</span></td>
          <td className="px-2 py-1.5 text-xs text-fg-muted whitespace-nowrap">{i.previous_state && i.previous_state !== i.state ? <span className="inline-flex items-center gap-1">was <StatusBadge state={i.previous_state} compact /></span> : <span className="text-fg-subtle">unchanged</span>}</td>
          <td className="px-2 py-1.5 text-xs whitespace-nowrap">{i.last_valid_at ? <RelativeTime value={i.last_valid_at} /> : <span className="text-stale">no valid evaluation</span>}</td>
          <td className="px-2 py-1.5 text-xs whitespace-nowrap">{i.check_id && i.issue_count > 0 ? (() => {
            const un = i.unacknowledged_count ?? i.issue_count, ack = i.issue_count - un;
            const href = `/issues?state=active&check_id=${i.check_id}${i.instance_id ? `&instance_id=${i.instance_id}` : ""}`;
            return <>{un > 0 ? <Link className="text-accent hover:underline tabular" to={`${href}&acknowledged=false`}>{un} issue{un === 1 ? "" : "s"}</Link> : null}
              {ack > 0 && <Link className={cn("tabular text-fg-muted hover:underline", un > 0 && "ml-1.5")} to={`${href}&acknowledged=true`}>{un > 0 ? "+" : ""}{ack} acknowledged</Link>}</>;
          })() : <span className="text-fg-subtle">—</span>}</td>
          <td className="pl-2 pr-3.5 py-1.5 text-xs truncate">{i.tickets.length ? i.tickets.slice(0, 3).join(", ") + (i.tickets.length > 3 ? ` +${i.tickets.length - 3}` : "") : i.issue_count > 0 && i.check_id ? <span className="text-warn">no ticket</span> : <span className="text-fg-subtle">—</span>}</td>
        </tr>
      ))}
    </>
  );
}
