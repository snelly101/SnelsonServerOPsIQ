/**
 * Assets in store or in transit, counted by type and sub type (down) against where they are (across),
 * with totals both ways. Select a number to list the assets behind it.
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Download } from "lucide-react";
import { Fragment, useState } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Card, CardHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { api, download } from "@/lib/api";
import { formatNumber } from "@/lib/utils";
import type { SourceState } from "./AssetsMatch";

interface StockColumn { key: string; state: "in_store" | "in_transit"; label: string }
interface SubTypeRow { sub_type: string | null; counts: Record<string, number>; total: number }
interface TypeRow { type: string | null; counts: Record<string, number>; total: number; sub_types: SubTypeRow[] }
export interface StockPivot {
  columns: StockColumn[]; types: TypeRow[]; totals: Record<string, number>; grand_total: number;
  states: { key: "in_store" | "in_transit"; label: string; total: number }[]; source: SourceState;
}
interface StockItem { id: number; name: string; type: string | null; sub_type: string | null; location: string | null; stock_state: string; status: string | null; compliance: string | null }
/** Which assets a selected number stands for. `undefined` = any; `""` = not set in the list. */
export interface StockSelection { label: string; column?: string; state?: string; asset_type?: string; sub_type?: string }

/** The header bands: "In store" over its places, "In transit" over its places. */
export function stockBands(columns: StockColumn[], states: StockPivot["states"]): { key: string; label: string; span: number }[] {
  return states.map((s) => ({ key: s.key, label: s.label, span: columns.filter((c) => c.state === s.key).length })).filter((b) => b.span > 0);
}

/** Words for what a selected number covers: "Dell · Pro 14 - Prospect House In Store". */
export function selectionLabel(type: string | null | undefined, subType: string | null | undefined, column?: StockColumn, state?: string): string {
  const what = type === undefined ? "All types" : [type || "No type", subType === undefined ? "" : subType || "no sub type"].filter(Boolean).join(" · ");
  const where = column ? column.label : state === "in_store" ? "all in store" : state === "in_transit" ? "all in transit" : "in store and in transit";
  return `${what} - ${where}`;
}

function Items({ sel, onClose }: { sel: StockSelection; onClose: () => void }) {
  const params = { column: sel.column, state: sel.state, asset_type: sel.asset_type, sub_type: sel.sub_type };
  const q = useQuery<{ items: StockItem[]; total: number }>({ queryKey: ["/asset-register/stock/items", params], queryFn: () => api.get("/asset-register/stock/items", params) });
  return (
    <Card className="mt-3">
      <CardHeader title={sel.label} description={q.data ? `${formatNumber(q.data.total)} asset${q.data.total === 1 ? "" : "s"}` : "Loading…"}
        actions={<>
          <Button size="sm" variant="ghost" onClick={() => download("/asset-register/stock/items", { ...params, format: "csv" }, "opsiq-assets-in-store-and-transit.csv")}><Download /> Export</Button>
          <Button size="sm" onClick={onClose}>Close</Button>
        </>} />
      {q.isLoading ? <Skeleton className="m-3 h-24" /> : q.error ? <ErrorState error={q.error} retry={() => q.refetch()} /> : (
        <div className="max-h-96 overflow-auto">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-surface">
              <tr className="border-b border-border text-left text-xs text-fg-muted">
                {["Name", "Type", "Sub type", "Location", "Status", "Compliance"].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {(q.data?.items ?? []).map((i) => (
                <tr key={i.id} className="border-b border-border/60">
                  <td className="px-3 py-1.5 font-medium">{i.name}</td>
                  <td className="px-3 py-1.5">{i.type ?? "—"}</td>
                  <td className="px-3 py-1.5">{i.sub_type ?? "—"}</td>
                  <td className="px-3 py-1.5 text-xs">{i.location ?? <span className="text-fg-subtle">none given</span>}</td>
                  <td className="px-3 py-1.5 text-xs">{i.status ?? "—"}</td>
                  <td className="px-3 py-1.5 text-xs">{i.compliance ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

export function AssetsStock() {
  const q = useQuery<StockPivot>({ queryKey: ["/asset-register/stock"], queryFn: () => api.get("/asset-register/stock") });
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [sel, setSel] = useState<StockSelection | null>(null);
  if (q.isLoading) return <Skeleton className="h-48" />;
  if (q.error) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  const p = q.data!;
  const src = p.source;
  if (!src.known) {
    return <Card><EmptyState variant="no-records" title="No asset list has been read yet">This table is built from the asset list workbook. Upload it on the Assets integration’s page (Administration → Integrations); the table fills in as soon as the upload has been applied.</EmptyState></Card>;
  }
  const bands = stockBands(p.columns, p.states);
  const toggle = (t: string) => setOpen((o) => { const n = new Set(o); if (n.has(t)) n.delete(t); else n.add(t); return n; });
  const num = (n: number | undefined, s: StockSelection, strong = false) => n
    ? <button type="button" className={`tabular hover:underline ${strong ? "font-semibold text-fg" : "text-accent"}`} onClick={() => setSel(s)}>{formatNumber(n)}</button>
    : <span className="tabular text-fg-subtle">0</span>;
  const stale = src.state === "stale";
  return (
    <>
      {stale && <p role="status" className="mb-2 rounded border border-warn/40 bg-warn-soft px-3 py-2 text-xs text-warn">The asset list is out of date: {src.explanation.replace(/^[^:]*: /, "")}. These counts are as of that file. Upload a new one on the Assets integration.</p>}
      <Card>
        <CardHeader title="In store and in transit" description={<>Count of assets by type against where they are. Select a type to see its sub types, or a number to list the assets.{p.states.map((s) => ` ${s.label}: ${formatNumber(s.total)}.`).join("")}</>}
          actions={<Button size="sm" variant="ghost" onClick={() => download("/asset-register/stock/items", { format: "csv" }, "opsiq-assets-in-store-and-transit.csv")}><Download /> Export all</Button>} />
        {p.grand_total === 0 ? <EmptyState variant="no-records" title="Nothing is in store or in transit">No asset in the list has a location that says “In Store” or “In Transit”, or that status.</EmptyState> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border/60 text-xs text-fg-muted">
                  <th scope="col" rowSpan={2} className="px-3 py-2 text-left align-bottom font-medium">Type</th>
                  {bands.map((b) => <th key={b.key} scope="colgroup" colSpan={b.span} className="border-l border-border/60 px-3 py-1.5 text-center font-semibold text-fg">{b.label}</th>)}
                  <th scope="col" rowSpan={2} className="border-l border-border/60 px-3 py-2 text-right align-bottom font-medium">Total</th>
                </tr>
                <tr className="border-b border-border text-xs text-fg-muted">
                  {p.columns.map((c, i) => <th key={c.key} scope="col" className={`px-3 py-2 text-right font-medium ${i === 0 || p.columns[i - 1].state !== c.state ? "border-l border-border/60" : ""}`}>{c.label}</th>)}
                </tr>
              </thead>
              <tbody>
                {p.types.map((t) => {
                  const key = t.type ?? "";
                  const isOpen = open.has(key);
                  const expandable = t.sub_types.length > 1 || t.sub_types[0]?.sub_type !== null;
                  return (
                    <Fragment key={key}>
                      <tr className="border-b border-border/60 hover:bg-muted/40">
                        <th scope="row" className="px-3 py-1.5 text-left font-medium">
                          {expandable
                            ? <button type="button" aria-expanded={isOpen} className="inline-flex items-center gap-1 hover:underline" onClick={() => toggle(key)}>{isOpen ? <ChevronDown className="size-3.5" aria-hidden /> : <ChevronRight className="size-3.5" aria-hidden />}{t.type ?? <span className="italic text-fg-muted">No type</span>}</button>
                            : <span className="pl-[1.125rem]">{t.type ?? <span className="italic text-fg-muted">No type</span>}</span>}
                        </th>
                        {p.columns.map((c) => <td key={c.key} className="px-3 py-1.5 text-right">{num(t.counts[c.key], { label: selectionLabel(t.type, undefined, c), column: c.key, asset_type: key })}</td>)}
                        <td className="px-3 py-1.5 text-right">{num(t.total, { label: selectionLabel(t.type, undefined), asset_type: key }, true)}</td>
                      </tr>
                      {isOpen && t.sub_types.map((st) => (
                        <tr key={`${key}|${st.sub_type ?? ""}`} className="border-b border-border/40 bg-muted/20 text-fg-muted">
                          <th scope="row" className="py-1 pl-9 pr-3 text-left text-xs font-normal">{st.sub_type ?? <span className="italic">No sub type</span>}</th>
                          {p.columns.map((c) => <td key={c.key} className="px-3 py-1 text-right text-xs">{num(st.counts[c.key], { label: selectionLabel(t.type, st.sub_type, c), column: c.key, asset_type: key, sub_type: st.sub_type ?? "" })}</td>)}
                          <td className="px-3 py-1 text-right text-xs">{num(st.total, { label: selectionLabel(t.type, st.sub_type), asset_type: key, sub_type: st.sub_type ?? "" }, true)}</td>
                        </tr>
                      ))}
                    </Fragment>
                  );
                })}
              </tbody>
              <tfoot>
                <tr className="text-sm font-semibold">
                  <th scope="row" className="px-3 py-2 text-left">Total</th>
                  {p.columns.map((c) => <td key={c.key} className="px-3 py-2 text-right">{num(p.totals[c.key], { label: selectionLabel(undefined, undefined, c), column: c.key }, true)}</td>)}
                  <td className="px-3 py-2 text-right">{num(p.grand_total, { label: selectionLabel(undefined, undefined) }, true)}</td>
                </tr>
              </tfoot>
            </table>
          </div>
        )}
        <p className="px-3 py-2 text-2xs text-fg-subtle">
          Source: the asset list{src.upload ? <> ({src.upload.filename}, uploaded <RelativeTime value={src.upload.uploaded_at} />{src.upload.uploaded_by ? ` by ${src.upload.uploaded_by}` : ""})</> : ""}.
          An asset counts as in store or in transit when its Location says so (“… In Store”, “In Transit …”) or, where it has no such location, when its Status does. Each column is the top level of the location; anything in use, disposed or in a comms room is not counted.
        </p>
      </Card>
      {sel && <Items sel={sel} onClose={() => setSel(null)} />}
    </>
  );
}
