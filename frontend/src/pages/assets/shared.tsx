/** Correlation helpers shared by the asset pages: match reason rendering, asset picker, action dialog. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/input";
import { Badge, ErrorNote } from "@/components/ui/misc";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import type { Paged } from "@/lib/types";
import { cn, titleCase } from "@/lib/utils";
import { assetTypeLabel } from "../domain/shared";
import type { AssetRow } from "./AssetTable";

export interface Decision {
  id: number; source_record_id: number | null; asset_id: string | null; previous_asset_id: string | null; decision: string; status: string;
  rule_id: string | null; rule_version: number | null; confidence: number | null; reason: Record<string, any>; actor: string; created_at: string;
  record_name?: string | null; record_type?: string | null; record_identifiers?: Record<string, string> | null; asset_name?: string | null;
}
export const DECISION_LABELS: Record<string, string> = {
  created: "New asset created", auto_linked: "Linked automatically by rule", suggested: "Suggested match", ambiguous: "Ambiguous - several candidates",
  confirmed: "Match confirmed by engineer", confirmed_suggestion: "Suggestion confirmed", rejected: "Match rejected", manual_link: "Linked manually",
  manual_merge: "Assets merged manually", auto_merged: "Assets merged automatically by rule", manual_split: "Record split into its own asset", excluded: "Excluded from matching", included: "Re-included in matching", reverted: "Reverted",
};
export const REVERTIBLE = new Set(["auto_linked", "manual_link", "confirmed", "manual_split", "manual_merge", "auto_merged", "rejected"]);

/** The exact reason two records were correlated: rule, version, anchors and the values that matched. */
export function MatchReason({ d }: { d: Pick<Decision, "reason" | "confidence" | "rule_version"> }) {
  const r = d.reason ?? {};
  const matched: any[] = r.matched ?? [];
  return (
    <div className="text-xs space-y-1">
      {r.rule && <div><span className="text-fg-muted">Rule:</span> {r.rule}{(r.rule_version ?? d.rule_version) ? <span className="text-fg-subtle"> (version {r.rule_version ?? d.rule_version})</span> : null}</div>}
      {matched.map((m, i) => (
        <div key={i} className="flex flex-wrap items-center gap-1.5">
          <Badge tone={m.required ? "accent" : "outline"}>{m.required ? "Required anchor" : "Supporting"}</Badge>
          <span>{titleCase(m.anchor)}{m.target_anchor && m.target_anchor !== m.anchor ? ` ↔ ${titleCase(m.target_anchor)}` : ""}</span>
          <span className="font-mono text-2xs rounded bg-muted px-1 py-px break-all">{String(m.value)}</span>
        </div>
      ))}
      {r.note && <div className="text-fg-muted">{r.note}</div>}
      {d.confidence !== null && d.confidence !== undefined && <div><span className="text-fg-muted">Confidence:</span> <span className="tabular">{Math.round(d.confidence * 100)}%</span></div>}
      {!r.rule && !matched.length && !r.note && (d.confidence === null || d.confidence === undefined) && <span className="text-fg-subtle">No further detail recorded.</span>}
    </div>
  );
}

/** Search-and-pick a canonical asset (by hostname, serial number or any identifier). */
export function AssetPicker({ value, onChange, excludeId }: { value: AssetRow | null; onChange: (a: AssetRow | null) => void; excludeId?: string }) {
  const [text, setText] = useState("");
  const [debounced, setDebounced] = useState("");
  useEffect(() => { const t = setTimeout(() => setDebounced(text.trim()), 250); return () => clearTimeout(t); }, [text]);
  const q = useQuery<Paged<AssetRow>>({ queryKey: ["/assets", "picker", debounced], queryFn: () => api.get("/assets", { q: debounced, page_size: 8, status: "active" }), enabled: debounced.length >= 2 });
  if (value) {
    return (
      <div className="flex items-center justify-between gap-2 rounded border border-border px-2.5 py-1.5 text-sm">
        <span className="min-w-0 truncate"><span className="font-medium">{value.display_name}</span> <span className="text-fg-muted">· {assetTypeLabel(value.asset_type)} · {value.ref}</span></span>
        <button type="button" className="text-xs text-accent hover:underline" onClick={() => onChange(null)}>Change</button>
      </div>
    );
  }
  const items = (q.data?.items ?? []).filter((a) => a.id !== excludeId);
  return (
    <div>
      <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search hostname, serial number or identifier" aria-label="Search assets" autoFocus />
      {debounced.length >= 2 && (
        <ul className="mt-1 max-h-52 overflow-auto rounded border border-border divide-y divide-border/60" role="listbox" aria-label="Matching assets">
          {q.isLoading && <li className="px-2.5 py-1.5 text-xs text-fg-muted">Searching…</li>}
          {q.isError && <li className="px-2.5 py-1.5 text-xs text-crit">{(q.error as Error).message}</li>}
          {!q.isLoading && !q.isError && items.length === 0 && <li className="px-2.5 py-1.5 text-xs text-fg-muted">No matching active assets.</li>}
          {items.map((a) => (
            <li key={a.id}><button type="button" role="option" aria-selected={false} className="w-full px-2.5 py-1.5 text-left text-sm hover:bg-muted" onClick={() => onChange(a)}>
              <span className="font-medium">{a.display_name}</span> <span className="text-xs text-fg-muted">· {assetTypeLabel(a.asset_type)} · {a.ref} · {a.sources.length} source record{a.sources.length === 1 ? "" : "s"}</span>
            </button></li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Generic confirm dialog for an audited correlation action (optional asset target + note). */
export function CorrelationActionDialog({ open, onClose, title, description, confirmLabel, needsAsset, excludeAssetId, noteRequired, danger, run, invalidate = ["/assets", "/correlation/decisions", "/records"], children }: {
  open: boolean; onClose: () => void; title: string; description: ReactNode; confirmLabel: string; needsAsset?: boolean; excludeAssetId?: string; noteRequired?: boolean; danger?: boolean;
  run: (args: { note: string; asset: AssetRow | null }) => Promise<unknown>; invalidate?: string[]; children?: ReactNode;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [note, setNote] = useState("");
  const [asset, setAsset] = useState<AssetRow | null>(null);
  useEffect(() => { if (open) { setNote(""); setAsset(null); } }, [open]);
  const m = useMutation({
    mutationFn: () => run({ note: note.trim(), asset }),
    onSuccess: () => { invalidate.forEach((k) => qc.invalidateQueries({ queryKey: [k] })); toast.success(`${title}: done. The action is recorded in the audit history and can be reverted.`); onClose(); },
  });
  const ready = (!needsAsset || asset) && (!noteRequired || note.trim().length > 0);
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()} title={title} description={description}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant={danger ? "danger" : "primary"} disabled={!ready} loading={m.isPending} onClick={() => m.mutate()}>{confirmLabel}</Button></>}>
      <div className={cn("space-y-3")}>
        {children}
        {needsAsset && <Field label="Target asset" required>{() => <AssetPicker value={asset} onChange={setAsset} excludeId={excludeAssetId} />}</Field>}
        <Field label="Reason / note" required={noteRequired} hint="Stored with the decision and in the audit history.">{(id) => <Textarea id={id} value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />}</Field>
        <ErrorNote error={m.error} />
      </div>
    </Dialog>
  );
}
