/** Canonical asset: everything every connected platform knows about one device, with provenance. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Link2, Merge, Scissors, ShieldOff, Tags, TriangleAlert, Undo2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Badge, Card, CardHeader, ErrorNote, KeyValue, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { CLASSIFICATION_LABELS, SeverityBadge } from "@/components/ui/status";
import { Tooltip } from "@/components/ui/tooltip";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames, useMeta } from "@/lib/queries";
import { cn, formatDateTime, formatMinutes, titleCase } from "@/lib/utils";
import { AttrValue, DiffView } from "../domain/RecordDetail";
import { assetTypeLabel } from "../domain/shared";
import { confidenceLabel, shortName } from "./AssetTable";
import { CorrelationActionDialog, DECISION_LABELS, MatchReason, REVERTIBLE, type Decision } from "./shared";

interface AttrSource { type: string; instance_id: string; record_id: number; at: string | null; conflicts: { type: string; record_id: number; value: any }[] }
interface AssetRecord {
  id: number; instance_id: string; instance_name: string; integration_type: string; category: string; kind: string; source_id: string; name: string; asset_type: string | null;
  identifiers: Record<string, string>; attributes: Record<string, any>; source_url: string | null; first_seen_at: string; last_seen_at: string; last_changed_at: string;
  missing_since: string | null; match_excluded: boolean; freshness_minutes: number;
}
interface Detail {
  id: string; ref: string; asset_type: string; display_name: string; status: string; group_labels: string[]; attributes: Record<string, any>; match_confidence: number | null;
  created_at: string; updated_at: string; open_issues: number; attribute_sources: Record<string, AttrSource>; merged_into_id: string | null;
  records: AssetRecord[]; coverage: { type_key: string; display_name: string; present: boolean }[]; decisions: Decision[];
  issues: { id: string; ref: string; title: string; severity: string; technical_state: string; workflow_state: string; classification: string; first_detected_at: string; last_detected_at: string; resolved_at: string | null; integration_type: string; tickets: string[] }[];
  changes: { changed_at: string; change_type: string; diff: Record<string, any>; source_record_id: number; integration_type: string }[];
  exclusions: { id: string; kind: string; reason: string; owner_name: string; expires_at: string | null; active: boolean; check_keys: string[]; created_at: string; created_by_name: string }[];
}

const SECTIONS: { title: string; attrs: [string, string][] }[] = [
  { title: "Identity & hardware", attrs: [["hostname", "Hostname"], ["serial_number", "Serial number"], ["manufacturer", "Manufacturer"], ["model", "Model"], ["ip_addresses", "IP addresses"], ["location", "Location"], ["power_state", "Power state"]] },
  { title: "Operating system & patching", attrs: [["os_name", "Operating system"], ["os_version", "OS version / build"], ["pending_reboot", "Pending reboot"]] },
  { title: "Management & compliance", attrs: [["management_state", "Management state"], ["compliance_state", "Compliance"], ["join_type", "Directory join type"], ["encryption_state", "Encryption"], ["primary_user", "Primary user"], ["last_contact_at", "Last check-in (authoritative source)"]] },
  { title: "Security & backup", attrs: [["protection_status", "Endpoint protection"], ["agent_version", "Security agent version"], ["last_restore_point_at", "Latest restore point"], ["backup_priority", "Backup Priority (vCenter)"], ["trend_required", "Trend Required (vCenter)"], ["tnr_reason", "TNR Reason (vCenter)"]] },
];

function Provenance({ attr, src, names }: { attr: string; src?: AttrSource; names: Record<string, string> }) {
  if (!src) return null;
  return (
    <span className="ml-2 inline-flex items-center gap-1.5 align-middle text-2xs text-fg-subtle">
      <Link to={`/records/${src.record_id}`} title={`Value taken from ${names[src.type] ?? src.type}`}><Badge tone="outline">{shortName(src.type, names)}</Badge></Link>
      {src.at && <RelativeTime value={src.at} />}
      {src.conflicts?.length > 0 && (
        <Tooltip content={<div className="space-y-0.5"><div className="font-medium">Other sources report a different {titleCase(attr).toLowerCase()}:</div>{src.conflicts.map((c, i) => <div key={i}>{names[c.type] ?? c.type}: {typeof c.value === "object" ? JSON.stringify(c.value) : String(c.value)}</div>)}<div className="text-fg-muted">Conflicting values are kept on each source record, not overwritten.</div></div>}>
          <span tabIndex={0} className="inline-flex items-center gap-0.5 rounded bg-warn-soft px-1 text-warn"><TriangleAlert className="size-3" aria-hidden />{src.conflicts.length} conflict{src.conflicts.length > 1 ? "s" : ""}</span>
        </Tooltip>
      )}
    </span>
  );
}

function ExclusionDialog({ assetId, open, onClose }: { assetId: string; open: boolean; onClose: () => void }) {
  const meta = useMeta();
  const { me } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [kind, setKind] = useState("no_backup_required");
  const [reason, setReason] = useState("");
  const [owner, setOwner] = useState(me.display_name);
  const [expires, setExpires] = useState("");
  const m = useMutation({
    mutationFn: () => api.post("/exclusions", { kind, asset_id: assetId, reason: reason.trim(), owner_name: owner.trim(), expires_at: expires ? new Date(expires + "T23:59:59").toISOString() : null }),
    onSuccess: () => { ["/assets", "/exclusions"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); toast.success("Exclusion recorded. It applies from the next evaluation and stays visible in assurance reporting."); setReason(""); onClose(); },
  });
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()} title="Create exclusion" description="Excludes this asset from the checks the exclusion type covers. Exclusions need a reason and an owner, are audited, and remain visible in assurance reporting."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={m.isPending} disabled={reason.trim().length < 3 || !owner.trim()} onClick={() => m.mutate()}>Create exclusion</Button></>}>
      <div className="space-y-3">
        <Field label="Exclusion type" required>{(id) => <Select id={id} value={kind} onChange={(e) => setKind(e.target.value)}>{(meta.data?.exclusion_kinds ?? [kind]).map((k: string) => <option key={k} value={k}>{titleCase(k)}</option>)}</Select>}</Field>
        <Field label="Reason" required>{(id) => <Textarea id={id} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
        <Field label="Owner" required>{(id) => <Input id={id} value={owner} onChange={(e) => setOwner(e.target.value)} />}</Field>
        <Field label="Expires" hint="Optional. Leave empty for no expiry.">{(id) => <Input id={id} type="date" value={expires} onChange={(e) => setExpires(e.target.value)} min={new Date().toISOString().slice(0, 10)} />}</Field>
        <ErrorNote error={m.error} />
      </div>
    </Dialog>
  );
}

function GroupsDialog({ asset, open, onClose }: { asset: Detail; open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const [text, setText] = useState(asset.group_labels.join(", "));
  const m = useMutation({
    mutationFn: () => api.patch(`/assets/${asset.id}`, { group_labels: text.split(",").map((s) => s.trim()).filter(Boolean) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["/assets"] }); onClose(); },
  });
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()} title="Asset groups" size="sm" description="Group labels let threshold policies target a set of assets (for example “production”)."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={m.isPending} onClick={() => m.mutate()}>Save</Button></>}>
      <Field label="Groups" hint="Comma separated.">{(id) => <Input id={id} value={text} onChange={(e) => setText(e.target.value)} />}</Field>
      <ErrorNote error={m.error} className="mt-2" />
    </Dialog>
  );
}

type Action = { kind: "merge" } | { kind: "split" | "link" | "exclude" | "include"; record: AssetRecord };

export function AssetDetail() {
  const { id } = useParams();
  const { can } = useAuth();
  const names = useIntegrationNames();
  const qc = useQueryClient();
  const toast = useToast();
  const [sp, setSp] = useSearchParams();
  const q = useQuery<Detail>({ queryKey: ["/assets", id], queryFn: () => api.get(`/assets/${id}`) });
  const [action, setAction] = useState<Action | null>(null);
  const [exclOpen, setExclOpen] = useState(false);
  const [groupsOpen, setGroupsOpen] = useState(false);
  const revert = useMutation({
    mutationFn: (did: number) => api.post(`/correlation/decisions/${did}/revert`),
    onSuccess: () => { ["/assets", "/correlation/decisions"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); toast.success("Decision reverted."); },
    onError: (e) => toast.error((e as Error).message),
  });
  const endExclusion = useMutation({
    mutationFn: (eid: string) => api.del(`/exclusions/${eid}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["/assets"] }); toast.success("Exclusion ended. It remains in the history."); },
    onError: (e) => toast.error((e as Error).message),
  });
  if (q.isLoading) return <div className="space-y-3"><Skeleton className="h-10 w-96" /><Skeleton className="h-72" /></div>;
  if (q.isError) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  const a = q.data!;
  const canCorrelate = can("assets.correlate");
  const active = a.issues.filter((i) => i.technical_state !== "resolved");
  const historical = a.issues.filter((i) => i.technical_state === "resolved");
  const activeExcl = a.exclusions.filter((e) => e.active && (!e.expires_at || new Date(e.expires_at) > new Date()));
  const tabs: { id: string; label: string; n?: number }[] = [
    { id: "overview", label: "Overview" }, { id: "records", label: "Source records", n: a.records.length }, { id: "issues", label: "Issues", n: active.length },
    { id: "matching", label: "Matching", n: undefined }, { id: "changes", label: "Change timeline" }, { id: "exclusions", label: "Exclusions", n: activeExcl.length },
  ];
  const tab = tabs.some((t) => t.id === sp.get("tab")) ? sp.get("tab")! : "overview";
  const shownAttrs = new Set(SECTIONS.flatMap((s) => s.attrs.map(([k]) => k)));
  const otherAttrs = Object.keys(a.attributes).filter((k) => !shownAttrs.has(k));

  const attrRow = (k: string, label: string): [ReactNode, ReactNode] => [label, a.attributes[k] === undefined || a.attributes[k] === null
    ? <span className="text-fg-subtle" title="No connected source provides this">—</span>
    : <span><AttrValue k={k} v={a.attributes[k]} /><Provenance attr={k} src={a.attribute_sources[k]} names={names} /></span>];

  const issueList = (list: Detail["issues"], empty: string) => (list.length === 0 ? <p className="px-3.5 py-3 text-sm text-fg-muted">{empty}</p> : (
    <table className="w-full text-sm"><thead><tr className="border-b text-left text-xs text-fg-muted [&>th]:px-3.5 [&>th]:py-1.5 [&>th]:font-medium"><th>Severity</th><th>Issue</th><th>Source</th><th>Classification</th><th>First detected</th><th>Last detected</th><th>Helpdesk ticket</th></tr></thead>
      <tbody>{list.map((i) => (
        <tr key={i.id} className="border-b last:border-0 [&>td]:px-3.5 [&>td]:py-1.5">
          <td><SeverityBadge severity={i.severity} /></td>
          <td><Link className="font-medium hover:underline" to={`/issues/${i.id}`}>{i.title}</Link> <span className="text-xs text-fg-subtle">{i.ref}</span></td>
          <td className="text-xs">{names[i.integration_type] ?? i.integration_type}</td>
          <td className="text-xs">{CLASSIFICATION_LABELS[i.classification] ?? i.classification}</td>
          <td><RelativeTime className="text-xs" value={i.first_detected_at} /></td>
          <td>{i.resolved_at ? <span className="text-xs">resolved <RelativeTime value={i.resolved_at} /></span> : <RelativeTime className="text-xs" value={i.last_detected_at} />}</td>
          <td className="text-xs">{i.tickets.length ? i.tickets.join(", ") : i.technical_state === "resolved" ? "—" : <span className="text-warn">No ticket</span>}</td>
        </tr>))}</tbody></table>));

  return (
    <>
      <PageHeader title={a.display_name || a.ref}
        description={<span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>{assetTypeLabel(a.asset_type)}</span><span className="text-fg-subtle">·</span><span className="tabular" title={`Immutable S.A.M. asset identifier: ${a.id}`}>{a.ref}</span>
          {a.status !== "active" && <Badge className="bg-unknown-soft text-unknown">{titleCase(a.status)}</Badge>}
          {a.group_labels.map((g) => <Badge key={g} tone="outline">{g}</Badge>)}
          <span className="text-fg-subtle">·</span><span>Match confidence {confidenceLabel(a.match_confidence)}</span>
          {activeExcl.length > 0 && <Badge className="bg-info-soft text-info"><ShieldOff className="size-3" /> {activeExcl.length} active exclusion{activeExcl.length > 1 ? "s" : ""}</Badge>}
        </span>}
        actions={<>
          {canCorrelate && <Button size="sm" onClick={() => setGroupsOpen(true)}><Tags /> Groups</Button>}
          {can("policies.write") && <Button size="sm" onClick={() => setExclOpen(true)}><ShieldOff /> Create exclusion</Button>}
          {canCorrelate && a.status === "active" && <Button size="sm" onClick={() => setAction({ kind: "merge" })}><Merge /> Merge into…</Button>}
        </>} />
      {a.status === "absent" && <div className="mb-3 rounded border border-border bg-muted/40 px-3 py-2 text-sm">No connected platform reports this device any more (it was deleted or merged at the source). It is kept here with its history, left out of the active inventory and checks, and becomes active again automatically if a platform reports it.</div>}
      {a.status === "merged" && a.merged_into_id && <div className="mb-3 rounded border border-border bg-muted/40 px-3 py-2 text-sm">This asset was merged into <Link className="text-accent hover:underline" to={`/assets/${a.merged_into_id}`}>another asset</Link>. The merge can be reverted from that asset's Matching tab.</div>}

      <div className="flex gap-4 border-b border-border overflow-x-auto" role="tablist">
        {tabs.map((t) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setSp(t.id === "overview" ? {} : { tab: t.id }, { replace: true })}
            className={cn("-mb-px whitespace-nowrap border-b-2 px-0.5 pb-2 pt-1 text-sm font-medium", tab === t.id ? "border-accent text-fg" : "border-transparent text-fg-muted hover:text-fg")}>
            {t.label}{t.n !== undefined && <Badge className="ml-1.5 tabular">{t.n}</Badge>}
          </button>
        ))}
      </div>

      <div className="pt-3" role="tabpanel">
        {tab === "overview" && (
          <div className="grid gap-3 xl:grid-cols-3">
            <div className="space-y-3 xl:col-span-2">
              {SECTIONS.map((s) => (
                <Card key={s.title}><CardHeader title={s.title} />
                  <div className="p-3.5"><KeyValue items={s.attrs.map(([k, l]) => attrRow(k, l))} /></div></Card>
              ))}
              {otherAttrs.length > 0 && <Card><CardHeader title="Other attributes" /><div className="p-3.5"><KeyValue items={otherAttrs.map((k) => attrRow(k, titleCase(k)))} /></div></Card>}
              <p className="text-xs text-fg-muted">Each value shows the platform it was taken from and when that platform last reported it. Which platform is authoritative for an attribute is set under Asset Matching Rules → attribute precedence.</p>
            </div>
            <div className="space-y-3">
              <Card>
                <CardHeader title="Platform coverage" description="Presence in each connected platform. “Not present” is a fact, not a fault - whether it is required is decided by coverage checks and exclusions." />
                <ul className="divide-y divide-border/60">{a.coverage.map((c) => (
                  <li key={c.type_key} className="flex items-center justify-between gap-2 px-3.5 py-1.5 text-sm">
                    <span>{c.display_name}</span>
                    {c.present ? <Badge className="bg-ok-soft text-ok">Present</Badge> : a.records.some((r) => r.integration_type === c.type_key) ? <Badge className="bg-unknown-soft text-unknown">No longer returned</Badge> : <Badge tone="outline">Not present</Badge>}
                  </li>))}</ul>
              </Card>
              <Card>
                <CardHeader title="Last check-in by source" description="Data freshness: when each platform last returned this device, and the device's own last contact where reported." />
                {a.records.length === 0 ? <p className="px-3.5 py-3 text-sm text-fg-muted">No source records.</p> : (
                  <ul className="divide-y divide-border/60">{a.records.map((r) => {
                    const contact = r.attributes.last_contact_at ?? r.attributes.last_sync_at ?? r.attributes.last_connected_at ?? r.attributes.last_sign_in_at ?? r.attributes.last_restore_point_at;
                    return (
                      <li key={r.id} className="px-3.5 py-1.5 text-sm">
                        <div className="flex items-center justify-between gap-2"><Link className="hover:underline truncate" to={`/records/${r.id}`}>{r.instance_name}</Link>
                          {r.missing_since ? <Badge className="bg-unknown-soft text-unknown">Missing since {formatDateTime(r.missing_since)}</Badge> : <span className="text-xs text-fg-muted">collected {formatMinutes(r.freshness_minutes)} ago</span>}</div>
                        <div className="text-2xs text-fg-subtle">Device last contact: {contact ? <RelativeTime value={contact} /> : "not reported by this source"}</div>
                      </li>);
                  })}</ul>)}
              </Card>
              <Card><CardHeader title="Active issues" actions={<Link className="text-xs text-accent hover:underline" to={`?tab=issues`}>All issues</Link>} />
                {active.length === 0 ? <p className="px-3.5 py-3 text-sm text-fg-muted">No active issues recorded for this asset.</p> : (
                  <ul className="divide-y divide-border/60">{active.slice(0, 8).map((i) => <li key={i.id} className="flex items-center gap-2 px-3.5 py-1.5 text-sm"><SeverityBadge severity={i.severity} compact /><Link className="truncate hover:underline" to={`/issues/${i.id}`}>{i.title}</Link></li>)}</ul>)}
              </Card>
            </div>
          </div>
        )}

        {tab === "records" && (a.records.length === 0 ? <Card><EmptyState variant="no-records" title="No source records">This asset no longer has any source records attached.</EmptyState></Card> : (
          <div className="flex gap-3 overflow-x-auto pb-2">
            {a.records.map((r) => (
              <Card key={r.id} className="w-[360px] shrink-0">
                <div className="border-b px-3.5 py-2.5">
                  <div className="flex items-center justify-between gap-2"><Link className="text-sm font-semibold hover:underline truncate" to={`/records/${r.id}`}>{r.name || r.source_id}</Link><Badge tone="accent">{shortName(r.integration_type, names)}</Badge></div>
                  <div className="mt-0.5 text-xs text-fg-muted">{r.instance_name} · {titleCase(r.kind)}</div>
                  <div className="mt-1 flex flex-wrap gap-1 text-2xs">
                    {r.missing_since ? <Badge className="bg-unknown-soft text-unknown">Missing from source since {formatDateTime(r.missing_since)}</Badge> : <Badge tone="outline">Collected {formatMinutes(r.freshness_minutes)} ago</Badge>}
                    {r.match_excluded && <Badge className="bg-info-soft text-info">Excluded from matching</Badge>}
                  </div>
                  {canCorrelate && (
                    <div className="mt-2 flex flex-wrap gap-1">
                      <Button size="sm" variant="ghost" onClick={() => setAction({ kind: "split", record: r })} disabled={a.records.length < 2} title={a.records.length < 2 ? "This is the asset's only record" : undefined}><Scissors /> Split</Button>
                      <Button size="sm" variant="ghost" onClick={() => setAction({ kind: "link", record: r })}><Link2 /> Link elsewhere</Button>
                      <Button size="sm" variant="ghost" onClick={() => setAction({ kind: r.match_excluded ? "include" : "exclude", record: r })}><Ban /> {r.match_excluded ? "Include in matching" : "Exclude from matching"}</Button>
                    </div>)}
                </div>
                <div className="p-3.5 space-y-3">
                  <div><div className="mb-1 text-xs font-medium text-fg-muted">Identifiers</div>
                    {Object.keys(r.identifiers).length ? <KeyValue items={Object.entries(r.identifiers).map(([k, v]) => [titleCase(k), <span key={k} className="font-mono text-xs break-all">{v}</span>])} /> : <p className="text-xs text-fg-subtle">None reported.</p>}</div>
                  <div><div className="mb-1 text-xs font-medium text-fg-muted">Attributes</div>
                    <KeyValue items={Object.entries(r.attributes).sort(([x], [y]) => x.localeCompare(y)).map(([k, v]) => [titleCase(k), <AttrValue key={k} k={k} v={v} />])} /></div>
                </div>
              </Card>
            ))}
          </div>))}

        {tab === "issues" && (
          <div className="space-y-3">
            <Card><CardHeader title={`Active issues (${active.length})`} description="Includes issues whose state is unknown because the source no longer returns the object." />{issueList(active, "No active issues recorded for this asset.")}</Card>
            <Card><CardHeader title={`Historical issues (${historical.length})`} description="Resolved issues are retained; a fault that returns re-opens the same issue as recurring." />{issueList(historical, "No resolved issues on record.")}</Card>
          </div>
        )}

        {tab === "matching" && (
          <Card>
            <CardHeader title="Matching decisions" description="Why each source record belongs to this asset: the rule, the anchors and the exact values that matched. Every decision can be reverted." />
            {a.decisions.length === 0 ? <EmptyState variant="no-records" title="No decisions recorded" className="py-6" /> : (
              <ol className="divide-y divide-border/60">{a.decisions.map((d) => {
                const rec = a.records.find((r) => r.id === d.source_record_id);
                return (
                  <li key={d.id} className="grid gap-2 px-3.5 py-2.5 md:grid-cols-[230px_1fr_auto]">
                    <div><div className="text-sm font-medium">{DECISION_LABELS[d.decision] ?? titleCase(d.decision)}</div>
                      <div className="text-xs text-fg-muted">{formatDateTime(d.created_at)} · {d.actor}</div>
                      <div className="mt-1 flex gap-1">{d.status === "reverted" && <Badge tone="outline">Reverted</Badge>}{d.status === "pending" && <Badge className="bg-info-soft text-info">Awaiting review</Badge>}</div></div>
                    <div className="min-w-0">
                      {d.source_record_id && <div className="mb-1 text-xs"><span className="text-fg-muted">Record:</span> <Link className="text-accent hover:underline" to={`/records/${d.source_record_id}`}>{rec ? `${rec.name} (${rec.instance_name})` : `#${d.source_record_id}`}</Link>
                        {d.asset_id && d.asset_id !== a.id && <> → <Link className="text-accent hover:underline" to={`/assets/${d.asset_id}`}>another asset</Link></>}</div>}
                      <MatchReason d={d} />
                    </div>
                    <div>{d.status === "pending" ? <Link className="text-xs text-accent hover:underline" to="/assets/correlation">Review</Link>
                      : canCorrelate && d.status === "active" && REVERTIBLE.has(d.decision) ? <Button size="sm" variant="ghost" loading={revert.isPending && revert.variables === d.id} onClick={() => revert.mutate(d.id)}><Undo2 /> Revert</Button> : null}</div>
                  </li>);
              })}</ol>)}
          </Card>
        )}

        {tab === "changes" && (
          <Card>
            <CardHeader title="Change timeline" description="Changes reported by any of this asset's source records (latest 200)." />
            {a.changes.length === 0 ? <EmptyState variant="no-records" title="No changes recorded" className="py-6" /> : (
              <ol className="divide-y divide-border/60">{a.changes.map((c, i) => (
                <li key={i} className="px-3.5 py-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                    <span><Badge tone="accent" className="mr-2">{shortName(c.integration_type, names)}</Badge><span className="font-medium">{({ created: "First seen", updated: "Changed", missing: "No longer returned by source", returned: "Returned by source again" } as Record<string, string>)[c.change_type] ?? c.change_type}</span></span>
                    <span className="text-xs text-fg-muted">{formatDateTime(c.changed_at)} · <Link className="text-accent hover:underline" to={`/records/${c.source_record_id}`}>record</Link></span>
                  </div>
                  <DiffView diff={c.diff} />
                </li>))}</ol>)}
          </Card>
        )}

        {tab === "exclusions" && (
          <Card>
            <CardHeader title="Exclusions" description="Policies that exclude this asset from checks. Ended and expired exclusions are kept for the record."
              actions={can("policies.write") ? <Button size="sm" onClick={() => setExclOpen(true)}><ShieldOff /> Create exclusion</Button> : undefined} />
            {a.exclusions.length === 0 ? <EmptyState variant="no-records" title="No exclusions" className="py-6">This asset is assessed by every check that applies to it.</EmptyState> : (
              <table className="w-full text-sm"><thead><tr className="border-b text-left text-xs text-fg-muted [&>th]:px-3.5 [&>th]:py-1.5 [&>th]:font-medium"><th>Type</th><th>Reason</th><th>Owner</th><th>Created</th><th>Expires</th><th>Status</th><th /></tr></thead>
                <tbody>{a.exclusions.map((e) => {
                  const expired = !!e.expires_at && new Date(e.expires_at) <= new Date();
                  return (
                    <tr key={e.id} className="border-b last:border-0 [&>td]:px-3.5 [&>td]:py-1.5 align-top">
                      <td>{titleCase(e.kind)}{e.check_keys?.length > 0 && <div className="text-2xs text-fg-subtle">{e.check_keys.join(", ")}</div>}</td><td className="max-w-sm">{e.reason}</td><td>{e.owner_name}</td>
                      <td className="text-xs">{formatDateTime(e.created_at)}<div className="text-fg-subtle">{e.created_by_name}</div></td><td className="text-xs">{e.expires_at ? formatDateTime(e.expires_at) : "No expiry"}</td>
                      <td>{!e.active ? <Badge tone="outline">Ended</Badge> : expired ? <Badge tone="outline">Expired</Badge> : <Badge className="bg-info-soft text-info">Active</Badge>}</td>
                      <td>{can("policies.write") && e.active && !expired && <Button size="sm" variant="ghost" onClick={() => endExclusion.mutate(e.id)}>End</Button>}</td>
                    </tr>);
                })}</tbody></table>)}
          </Card>
        )}
      </div>

      <CorrelationActionDialog open={action?.kind === "merge"} onClose={() => setAction(null)} title="Merge into another asset" confirmLabel="Merge" needsAsset excludeAssetId={a.id} noteRequired
        description="Moves all of this asset's source records onto the asset you choose. Only merge when both are certainly the same device. Audited and reversible."
        run={({ note, asset }) => api.post(`/assets/${a.id}/merge`, { into_asset_id: asset!.id, note })} />
      {action && action.kind !== "merge" && (
        <CorrelationActionDialog open onClose={() => setAction(null)} noteRequired={action.kind !== "include"}
          needsAsset={action.kind === "link"} excludeAssetId={a.id} danger={action.kind === "split"}
          title={{ split: "Split record into its own asset", link: "Link record to another asset", exclude: "Exclude record from matching", include: "Include record in matching" }[action.kind]}
          confirmLabel={{ split: "Split", link: "Link", exclude: "Exclude", include: "Include" }[action.kind]}
          description={{
            split: "Detaches this source record into a new asset and remembers that it must not be matched back to this one. Use when two different devices were combined. Audited and reversible.",
            link: "Moves this source record to the asset you choose. Audited and reversible.",
            exclude: "The record stays in the inventory but automatic matching will ignore it (for example a stale or retired source record). Audited.",
            include: "Automatic matching will consider this record again.",
          }[action.kind]}
          run={({ note, asset }) => action.kind === "split" ? api.post(`/records/${action.record.id}/split`, { note })
            : action.kind === "link" ? api.post(`/records/${action.record.id}/link`, { asset_id: asset!.id, note })
            : api.post(`/records/${action.record.id}/match-exclusion`, { excluded: action.kind === "exclude", note })}>
          <p className="text-sm">Record: <span className="font-medium">{action.record.name}</span> <span className="text-fg-muted">({action.record.instance_name})</span></p>
        </CorrelationActionDialog>
      )}
      <ExclusionDialog assetId={a.id} open={exclOpen} onClose={() => setExclOpen(false)} />
      {groupsOpen && <GroupsDialog asset={a} open onClose={() => setGroupsOpen(false)} />}
    </>
  );
}
