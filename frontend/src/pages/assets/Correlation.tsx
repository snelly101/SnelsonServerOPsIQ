import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Undo2, X } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DataTable, type Column } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, ErrorNote, PageHeader, RelativeTime } from "@/components/ui/misc";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames } from "@/lib/queries";
import type { Paged } from "@/lib/types";
import { cn, formatDateTime, titleCase } from "@/lib/utils";
import { assetTypeLabel } from "../domain/shared";
import type { AssetRow } from "./AssetTable";
import { DECISION_LABELS, MatchReason, REVERTIBLE, type Decision } from "./shared";

function Identifiers({ ids }: { ids?: Record<string, string> | null }) {
  const e = Object.entries(ids ?? {});
  if (!e.length) return <span className="text-fg-subtle text-xs">No identifiers</span>;
  return <div className="text-2xs text-fg-muted space-y-px">{e.slice(0, 4).map(([k, v]) => <div key={k} className="truncate">{titleCase(k)}: <span className="font-mono">{v}</span></div>)}{e.length > 4 && <div>+{e.length - 4} more</div>}</div>;
}

/** Confirm a suggestion; for ambiguous matches the engineer must choose which candidate asset is right. */
function ConfirmDialog({ d, onClose }: { d: Decision | null; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [choice, setChoice] = useState<string>("");
  const candidates: string[] = d?.asset_id ? [] : d?.reason?.candidates ?? [];
  const cq = useQuery<AssetRow[]>({
    queryKey: ["/assets", "candidates", candidates], enabled: !!d && candidates.length > 0,
    queryFn: () => Promise.all(candidates.map((id) => api.get<AssetRow>(`/assets/${id}`))),
  });
  const m = useMutation({
    mutationFn: () => api.post(`/correlation/decisions/${d!.id}/confirm`, { asset_id: d!.asset_id ? null : choice }),
    onSuccess: () => { ["/correlation/decisions", "/assets"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); toast.success("Match confirmed. The record has been linked; this can be reverted from the decision history."); onClose(); },
  });
  if (!d) return null;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()} title="Confirm match" description="Links the source record to the selected asset. The decision is audited and reversible."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={m.isPending} disabled={!d.asset_id && !choice} onClick={() => m.mutate()}>Confirm match</Button></>}>
      <div className="space-y-3 text-sm">
        <div><span className="text-fg-muted">Record:</span> <span className="font-medium">{d.record_name}</span></div>
        {d.asset_id ? <div><span className="text-fg-muted">Link to asset:</span> <Link className="text-accent hover:underline" to={`/assets/${d.asset_id}`}>{d.asset_name ?? d.asset_id}</Link></div> : (
          <fieldset>
            <legend className="mb-1 text-xs font-medium text-fg-muted">Several assets share these identifiers - choose the correct one</legend>
            {cq.isLoading ? <p className="text-xs text-fg-muted">Loading candidates…</p> : cq.isError ? <ErrorNote error={cq.error} /> : (cq.data ?? []).map((a) => (
              <label key={a.id} className={cn("mb-1 flex cursor-pointer items-start gap-2 rounded border px-2.5 py-1.5", choice === a.id ? "border-accent" : "border-border")}>
                <input type="radio" name="candidate" className="mt-1" checked={choice === a.id} onChange={() => setChoice(a.id)} />
                <span className="min-w-0"><span className="font-medium">{a.display_name}</span> <span className="text-xs text-fg-muted">· {assetTypeLabel(a.asset_type)} · {a.ref}</span>
                  <span className="block text-2xs text-fg-muted">Serial {a.attributes?.serial_number ?? "—"} · OS {a.attributes?.os_name ?? "—"} · <Link className="text-accent hover:underline" to={`/assets/${a.id}`} target="_blank">open</Link></span></span>
              </label>
            ))}
          </fieldset>
        )}
        <div className="rounded border border-border bg-muted/40 p-2"><MatchReason d={d} /></div>
        <ErrorNote error={m.error} />
      </div>
    </Dialog>
  );
}

export function Correlation() {
  const { can } = useAuth();
  const names = useIntegrationNames();
  const qc = useQueryClient();
  const toast = useToast();
  const [sp, setSp] = useSearchParams();
  const view = sp.get("view") === "history" ? "history" : "pending";
  const [confirm, setConfirm] = useState<Decision | null>(null);
  const canAct = can("assets.correlate");
  const pendingCount = useQuery<Paged<Decision>>({ queryKey: ["/correlation/decisions", "count"], queryFn: () => api.get("/correlation/decisions", { status: "pending", page_size: 1 }) });
  const act = useMutation({
    mutationFn: ({ id, action }: { id: number; action: "reject" | "revert" }) => api.post(`/correlation/decisions/${id}/${action}`),
    onSuccess: (_d, v) => { ["/correlation/decisions", "/assets"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })); toast.success(v.action === "reject" ? "Suggestion rejected. These records will not be suggested together again." : "Decision reverted."); },
    onError: (e) => toast.error((e as Error).message),
  });

  const rules = useQuery<{ name: string }[]>({ queryKey: ["/correlation/rules"], queryFn: () => api.get("/correlation/rules") });
  const bulk = useMutation({
    mutationFn: ({ ids, action }: { ids: number[]; action: "confirm" | "reject" }) =>
      api.post<{ done: number; skipped: { id: number; reason: string }[] }>("/correlation/decisions/bulk", { ids, action }),
    onSuccess: (r, v) => {
      ["/correlation/decisions", "/assets"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
      const verb = v.action === "confirm" ? "confirmed" : "rejected";
      const skipped = r.skipped.length ? ` ${r.skipped.length} skipped (${r.skipped[0].reason}).` : "";
      toast.success(`${r.done} suggestion${r.done === 1 ? "" : "s"} ${verb}; each is audited and can be reverted from the decision history.${skipped}`);
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const recordCol: Column<Decision> = { id: "record", header: "Source record", pinned: true, minWidth: 230, cell: (d) => (
    <div className="min-w-0">{d.source_record_id ? <Link className="font-medium hover:underline" to={`/records/${d.source_record_id}`}>{d.record_name ?? `Record ${d.source_record_id}`}</Link> : <span className="text-fg-subtle">—</span>}
      <div className="text-2xs text-fg-subtle">{d.record_type ? names[d.record_type] ?? d.record_type : ""}</div></div>) };
  const assetCol: Column<Decision> = { id: "asset", header: "Asset", minWidth: 200, cell: (d) => (d.asset_id ? <Link className="hover:underline" to={`/assets/${d.asset_id}`}>{d.asset_name ?? "Open asset"}</Link>
    : <span className="text-xs text-fg-muted">{(d.reason?.candidates ?? []).length} candidate assets</span>) };
  const reasonCol: Column<Decision> = { id: "reason", header: "Why", minWidth: 320, cell: (d) => <MatchReason d={d} /> };

  const pendingCols: Column<Decision>[] = [
    recordCol, { id: "ids", header: "Record identifiers", width: 240, cell: (d) => <Identifiers ids={d.record_identifiers} /> },
    { id: "kind", header: "Suggestion", width: 150, cell: (d) => <Badge className={d.decision === "ambiguous" ? "bg-warn-soft text-warn" : "bg-info-soft text-info"}>{d.decision === "ambiguous" ? "Ambiguous" : "Suggested match"}</Badge> },
    assetCol, reasonCol,
    { id: "confidence", header: "Confidence", sortKey: "confidence", width: 100, align: "right", cell: (d) => (d.confidence != null ? <span className="tabular">{Math.round(d.confidence * 100)}%</span> : "—") },
    { id: "created", header: "Raised", sortKey: "created_at", width: 110, cell: (d) => <RelativeTime value={d.created_at} /> },
    ...(canAct ? [{ id: "actions", header: "", width: 190, cell: (d: Decision) => (
      <span className="flex gap-1.5"><Button size="sm" onClick={() => setConfirm(d)}><Check /> Confirm</Button><Button size="sm" variant="ghost" onClick={() => act.mutate({ id: d.id, action: "reject" })}><X /> Reject</Button></span>) } as Column<Decision>] : []),
  ];
  const historyCols: Column<Decision>[] = [
    { id: "created", header: "When", sortKey: "created_at", width: 150, cell: (d) => <span className="text-xs whitespace-nowrap">{formatDateTime(d.created_at)}</span> },
    { id: "decision", header: "Decision", width: 230, cell: (d) => <span>{DECISION_LABELS[d.decision] ?? titleCase(d.decision)}{d.status === "reverted" && d.decision !== "reverted" && <Badge tone="outline" className="ml-1.5">Reverted</Badge>}{d.status === "pending" && <Badge tone="outline" className="ml-1.5">Pending</Badge>}</span> },
    recordCol, assetCol, reasonCol,
    { id: "actor", header: "By", width: 130, cell: (d) => <span className="text-xs">{d.actor}</span> },
    ...(canAct ? [{ id: "actions", header: "", width: 110, cell: (d: Decision) => (d.status === "active" && REVERTIBLE.has(d.decision)
      ? <Button size="sm" variant="ghost" onClick={() => act.mutate({ id: d.id, action: "revert" })}><Undo2 /> Revert</Button> : null) } as Column<Decision>] : []),
  ];
  const tabs = [{ id: "pending", label: "Awaiting review", n: pendingCount.data?.total }, { id: "history", label: "Decision history", n: undefined }];
  return (
    <>
      <PageHeader title="Asset Correlation"
        description="How source records are combined into assets. Records are linked automatically only when a rule's required anchors match exactly one compatible asset; anything less certain is suggested here for an engineer to decide. Every decision shows why it was made and can be reverted." />
      <div className="flex gap-4 border-b border-border" role="tablist">
        {tabs.map((t) => (
          <button key={t.id} role="tab" aria-selected={view === t.id} onClick={() => setSp(t.id === "pending" ? {} : { view: t.id })}
            className={cn("-mb-px border-b-2 px-0.5 pb-2 pt-1 text-sm font-medium", view === t.id ? "border-accent text-fg" : "border-transparent text-fg-muted hover:text-fg")}>
            {t.label}{t.n !== undefined && <Badge className="ml-1.5 tabular">{t.n}</Badge>}
          </button>
        ))}
      </div>
      <div className="pt-3">
        {view === "pending" ? (
          <DataTable<Decision> key="pending" tableId="correlation-pending" endpoint="/correlation/decisions" columns={pendingCols} rowKey={(d) => d.id} baseParams={{ status: "pending" }}
            filters={[{ key: "decision", label: "Type", type: "select", options: [{ value: "suggested", label: "Suggested match" }, { value: "ambiguous", label: "Ambiguous" }] },
              { key: "rule", label: "Rule", type: "select", options: (rules.data ?? []).map((r) => ({ value: r.name, label: r.name })) }]}
            selectable={canAct}
            bulkActions={(rows, clear) => {
              const ids = rows.map((d) => d.id);
              const ambiguous = rows.filter((d) => !d.asset_id).length;
              const run = (action: "confirm" | "reject") => bulk.mutate({ ids, action }, { onSuccess: clear });
              return (
                <>
                  <Button size="sm" variant="primary" loading={bulk.isPending} disabled={ambiguous === rows.length} onClick={() => run("confirm")}><Check /> Confirm {rows.length - ambiguous} selected</Button>
                  <Button size="sm" loading={bulk.isPending} onClick={() => run("reject")}><X /> Reject selected</Button>
                  {ambiguous > 0 && <span className="text-xs text-fg-muted">{ambiguous} ambiguous {ambiguous === 1 ? "item needs" : "items need"} an individual choice and will be skipped.</span>}
                </>
              );
            }}
            defaultSort="-confidence" exportName={false} emptyTitle="No suggested matches awaiting review"
            emptyBody="Either every record matched confidently, or no rule produced a candidate. Matching rules are managed under Administration → Asset Matching Rules." />
        ) : (
          <DataTable<Decision> key="history" tableId="correlation-history" endpoint="/correlation/decisions" columns={historyCols} rowKey={(d) => d.id}
            filters={[{ key: "decision", label: "Decision", type: "select", options: Object.entries(DECISION_LABELS).map(([value, label]) => ({ value, label })) },
              { key: "status", label: "Status", type: "select", options: [{ value: "active", label: "Active" }, { value: "pending", label: "Pending" }, { value: "reverted", label: "Reverted" }] }]}
            quickFilters={[{ id: "manual", label: "Manual actions", filters: { decision: "manual_link,manual_merge,manual_split,confirmed,rejected,excluded" } }, { id: "auto", label: "Automatic links", filters: { decision: "auto_linked" } }]}
            defaultSort="-created_at" exportName={false} emptyTitle="No correlation decisions recorded" />
        )}
      </div>
      <ConfirmDialog d={confirm} onClose={() => setConfirm(null)} />
    </>
  );
}
