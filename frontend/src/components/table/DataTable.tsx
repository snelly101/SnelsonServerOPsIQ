import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Bookmark, ChevronDown, ChevronLeft, ChevronRight, Columns3, Download, RotateCw, Search, Trash2, X } from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { api, download } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Paged } from "@/lib/types";
import { cn, formatNumber } from "@/lib/utils";
import { Button } from "../ui/button";
import { Checkbox } from "../ui/checkbox";
import { Dialog } from "../ui/dialog";
import { DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "../ui/dropdown-menu";
import { EmptyState, ErrorState, type EmptyVariant } from "../ui/empty-state";
import { Field, Input, Select } from "../ui/input";
import { Skeleton } from "../ui/misc";
import { useToast } from "../ui/toast";
import { nextSort, parseTableState, toApiParams, writeTableState, type TableState } from "./state";

export interface Column<T> {
  id: string;
  header: string;
  cell: (row: T) => ReactNode;
  /** API sort key; omit for unsortable columns. */
  sortKey?: string;
  width?: number;
  minWidth?: number;
  align?: "left" | "right";
  defaultHidden?: boolean;
  /** Cannot be hidden (identity columns). */
  pinned?: boolean;
}
export interface FilterDef {
  key: string;
  label: string;
  type: "select" | "text" | "checkbox";  // checkbox sets the param to "true" when ticked
  options?: { value: string; label: string }[];
  placeholder?: string;
}
export interface QuickFilter {
  id: string;
  label: string;
  /** Filter params this chip sets. Chips are exclusive: selecting one replaces the filters. */
  filters: Record<string, string>;
  count?: number | null;
}
export interface DataTableProps<T> {
  /** Stable id: used for saved views (/api/views?page=) and per-user layout preferences. */
  tableId: string;
  endpoint: string;
  columns: Column<T>[];
  rowKey: (row: T) => string | number;
  baseParams?: Record<string, unknown>;
  filters?: FilterDef[];
  quickFilters?: QuickFilter[];
  defaultFilters?: Record<string, string>;
  defaultSort?: string;
  /** Extra URL params passed straight to the API (deep-link filters without a control, e.g. check_id). label shown on a removable chip. */
  passthrough?: Record<string, string>;
  searchable?: boolean | string;
  exportName?: string | false;
  selectable?: boolean;
  bulkActions?: (rows: T[], clear: () => void) => ReactNode;
  renderExpanded?: (row: T) => ReactNode;
  onRowClick?: (row: T) => void;
  /** Shown instead of "no records" when the table is empty and unfiltered. */
  emptyVariant?: EmptyVariant;
  emptyTitle?: string;
  emptyBody?: ReactNode;
  refetchInterval?: number;
  toolbar?: ReactNode;
}

interface Layout { hidden?: string[]; widths?: Record<string, number>; pageSize?: number }
interface SavedView { id: string; name: string; state: Record<string, string>; is_shared: boolean; own: boolean }

export function DataTable<T>(props: DataTableProps<T>) {
  const { tableId, endpoint, columns, rowKey, filters = [], quickFilters = [], selectable, renderExpanded } = props;
  const { me, setPref } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [sp, setSp] = useSearchParams();
  const layout: Layout = me.preferences?.tables?.[tableId] ?? {};
  const setLayout = useCallback(
    (patch: Layout) => setPref("tables", { ...(me.preferences?.tables ?? {}), [tableId]: { ...layout, ...patch } }),
    [layout, me.preferences, setPref, tableId],
  );

  const filterKeys = useMemo(() => Array.from(new Set([...filters.map((f) => f.key), ...quickFilters.flatMap((q) => Object.keys(q.filters)), ...Object.keys(props.defaultFilters ?? {}), ...Object.keys(props.passthrough ?? {})])), [filters, quickFilters, props.defaultFilters, props.passthrough]);
  const defaults = useMemo(() => ({ sort: props.defaultSort, pageSize: layout.pageSize ?? 50, filters: props.defaultFilters }), [props.defaultSort, layout.pageSize, props.defaultFilters]);
  const state = useMemo(() => parseTableState(sp, filterKeys, defaults), [sp, filterKeys, defaults]);
  const setState = useCallback(
    (patch: Partial<TableState>, opts: { keepPage?: boolean } = {}) => {
      const next = { ...state, ...patch, page: opts.keepPage ? (patch.page ?? state.page) : (patch.page ?? 1) };
      setSp(writeTableState(sp, next, filterKeys, defaults), { replace: true });
    },
    [state, sp, setSp, filterKeys, defaults],
  );

  const params = toApiParams(state, props.baseParams);
  const query = useQuery<Paged<T>>({
    queryKey: [endpoint, params],
    queryFn: () => api.get(endpoint, params),
    placeholderData: keepPreviousData,
    refetchInterval: props.refetchInterval,
  });
  const rows = query.data?.items ?? [];
  const total = query.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / state.pageSize));

  // search box (debounced into the URL)
  const [qText, setQText] = useState(state.q);
  useEffect(() => setQText(state.q), [state.q]);
  useEffect(() => {
    if (qText === state.q) return;
    const t = setTimeout(() => setState({ q: qText }), 300);
    return () => clearTimeout(t);
  }, [qText]); // eslint-disable-line react-hooks/exhaustive-deps

  // selection + expansion
  const [selected, setSelected] = useState<Map<string | number, T>>(new Map());
  const [expanded, setExpanded] = useState<Set<string | number>>(new Set());
  useEffect(() => setSelected(new Map()), [endpoint, JSON.stringify(state.filters), state.q]);
  const pageKeys = rows.map(rowKey);
  const allOnPage = pageKeys.length > 0 && pageKeys.every((k) => selected.has(k));
  const someOnPage = pageKeys.some((k) => selected.has(k));

  // columns: visibility + widths
  const hidden = new Set(layout.hidden ?? columns.filter((c) => c.defaultHidden).map((c) => c.id));
  const visible = columns.filter((c) => c.pinned || !hidden.has(c.id));
  const [dragWidths, setDragWidths] = useState<Record<string, number>>({});
  const widths = { ...(layout.widths ?? {}), ...dragWidths };
  const drag = useRef<{ id: string; x: number; w: number; min: number } | null>(null);
  const startResize = (e: React.PointerEvent, col: Column<T>) => {
    e.preventDefault();
    e.stopPropagation();
    const th = (e.currentTarget as HTMLElement).closest("th")!;
    drag.current = { id: col.id, x: e.clientX, w: th.getBoundingClientRect().width, min: col.minWidth ?? 60 };
    const move = (ev: PointerEvent) => {
      const d = drag.current;
      if (d) setDragWidths((w) => ({ ...w, [d.id]: Math.max(d.min, Math.round(d.w + ev.clientX - d.x)) }));
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      drag.current = null;
      setDragWidths((w) => {
        setLayout({ widths: { ...(layout.widths ?? {}), ...w } });
        return w;
      });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const df = props.defaultFilters ?? {};
  const isDefault = !state.q && Object.keys(state.filters).length === Object.keys(df).length && Object.keys(df).every((k) => state.filters[k] === df[k]);
  const activeQuick = quickFilters.find((qf) => {
    const keys = Object.keys(qf.filters);
    return keys.length === Object.keys(state.filters).length && keys.every((k) => state.filters[k] === qf.filters[k]);
  });

  // saved views
  const views = useQuery<SavedView[]>({ queryKey: ["views", tableId], queryFn: () => api.get("/views", { page: tableId }), staleTime: 60_000 });
  const [saveOpen, setSaveOpen] = useState(false);
  const [viewName, setViewName] = useState("");
  const [viewShared, setViewShared] = useState(false);
  const saveView = useMutation({
    mutationFn: () => api.post("/views", { page: tableId, name: viewName.trim(), is_shared: viewShared, state: Object.fromEntries(writeTableState(new URLSearchParams(), { ...state, page: 1 }, filterKeys, defaults)) }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["views", tableId] });
      setSaveOpen(false);
      setViewName("");
      toast.success("View saved");
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const deleteView = useMutation({
    mutationFn: (id: string) => api.del(`/views/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["views", tableId] }),
    onError: (e: Error) => toast.error(e.message),
  });
  const applyView = (v: SavedView) => {
    const next = new URLSearchParams(sp);
    for (const k of [...filterKeys, "page", "page_size", "sort", "q"]) next.delete(k);
    for (const [k, val] of Object.entries(v.state)) next.set(k, val);
    setSp(next);
  };

  const [exporting, setExporting] = useState(false);
  const doExport = async () => {
    setExporting(true);
    try {
      const { page: _p, page_size: _s, ...rest } = params as any;
      await download(endpoint, { ...rest, format: "csv" }, `${props.exportName || tableId}.csv`);
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setExporting(false);
    }
  };

  const colCount = visible.length + (selectable ? 1 : 0) + (renderExpanded ? 1 : 0);
  const searchParamLabel = typeof props.searchable === "string" ? props.searchable : "Search";

  return (
    <div className="rounded-md border border-border bg-surface" data-table={tableId}>
      {quickFilters.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-3 pt-2.5" role="group" aria-label="Quick filters">
          {quickFilters.map((qf) => {
            const active = activeQuick?.id === qf.id;
            return (
              <button key={qf.id} type="button" aria-pressed={active} onClick={() => setState({ filters: active ? df : qf.filters, q: "" })}
                className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium transition-colors",
                  active ? "border-accent bg-accent-soft text-accent" : "border-border text-fg-muted hover:bg-muted hover:text-fg")}>
                {qf.label}
                {qf.count !== undefined && qf.count !== null && <span className="tabular text-2xs opacity-80">{formatNumber(qf.count)}</span>}
              </button>
            );
          })}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 px-3 py-2.5 border-b">
        {props.searchable !== false && (
          <div className="relative w-full sm:w-64">
            <Search className="absolute left-2 top-1/2 -translate-y-1/2 size-3.5 text-fg-subtle" aria-hidden />
            <Input value={qText} onChange={(e) => setQText(e.target.value)} placeholder={`${searchParamLabel}…`} aria-label={searchParamLabel} className="pl-7 h-7" />
          </div>
        )}
        {filters.map((f) =>
          f.type === "checkbox" ? (
            <label key={f.key} title={f.placeholder} className={cn("inline-flex h-7 cursor-pointer select-none items-center gap-1.5 rounded border border-border px-2 text-xs", state.filters[f.key] === "true" && "border-accent text-accent")}>
              <input type="checkbox" className="size-3.5 accent-[hsl(var(--accent))]" checked={state.filters[f.key] === "true"}
                onChange={(e) => {
                  const next = { ...state.filters };
                  if (e.target.checked) next[f.key] = "true";
                  else delete next[f.key];
                  setState({ filters: next });
                }} />
              {f.label}
            </label>
          ) : f.type === "select" ? (
            <Select key={f.key} aria-label={f.label} value={state.filters[f.key] ?? ""} className={cn("h-7 w-auto max-w-[190px] text-xs", state.filters[f.key] && "border-accent text-accent")}
              onChange={(e) => {
                const next = { ...state.filters };
                if (e.target.value) next[f.key] = e.target.value;
                else delete next[f.key];
                setState({ filters: next });
              }}>
              <option value="">{f.label}: any</option>
              {f.options?.map((o) => <option key={o.value} value={o.value}>{f.label}: {o.label}</option>)}
            </Select>
          ) : (
            <TextFilter key={f.key} def={f} value={state.filters[f.key] ?? ""} onCommit={(v) => {
              const next = { ...state.filters };
              if (v) next[f.key] = v;
              else delete next[f.key];
              setState({ filters: next });
            }} />
          ),
        )}
        {Object.entries(props.passthrough ?? {}).filter(([k]) => state.filters[k]).map(([k, label]) => (
          <span key={k} className="inline-flex items-center gap-1 rounded border border-accent bg-accent-soft px-1.5 h-7 text-xs text-accent">
            {label}
            <button type="button" aria-label={`Remove filter: ${label}`} className="rounded hover:bg-accent/15" onClick={() => { const next = { ...state.filters }; delete next[k]; setState({ filters: next }); }}><X className="size-3" /></button>
          </span>
        ))}
        {!isDefault && (
          <Button variant="ghost" size="sm" onClick={() => setSp(writeTableState(sp, { ...state, page: 1, q: "", filters: df }, filterKeys, defaults), { replace: true })}>
            <X /> Clear
          </Button>
        )}
        <div className="ml-auto flex items-center gap-1.5">
          {props.toolbar}
          <Button variant="ghost" size="icon" aria-label="Refresh" onClick={() => query.refetch()} title="Refresh">
            <RotateCw className={cn(query.isFetching && "animate-spin")} />
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button variant="ghost" size="sm"><Bookmark /> Views <ChevronDown /></Button></DropdownMenuTrigger>
            <DropdownMenuContent className="w-64">
              <DropdownMenuLabel>Saved views</DropdownMenuLabel>
              {views.data?.length ? views.data.map((v) => (
                <DropdownMenuItem key={v.id} onSelect={() => applyView(v)} className="justify-between">
                  <span className="truncate">{v.name}{v.is_shared && <span className="ml-1.5 text-2xs text-fg-subtle">shared</span>}</span>
                  {v.own && (
                    <button aria-label={`Delete view ${v.name}`} className="p-0.5 rounded hover:bg-border" onClick={(e) => { e.stopPropagation(); e.preventDefault(); deleteView.mutate(v.id); }}>
                      <Trash2 />
                    </button>
                  )}
                </DropdownMenuItem>
              )) : <p className="px-2 py-1.5 text-xs text-fg-subtle">No saved views yet</p>}
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => setSaveOpen(true)}>Save current view…</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button variant="ghost" size="sm" aria-label="Choose columns"><Columns3 /> Columns</Button></DropdownMenuTrigger>
            <DropdownMenuContent>
              <DropdownMenuLabel>Visible columns</DropdownMenuLabel>
              {columns.filter((c) => !c.pinned).map((c) => (
                <DropdownMenuCheckboxItem key={c.id} checked={!hidden.has(c.id)} onCheckedChange={(on) => {
                  const h = new Set(hidden);
                  if (on) h.delete(c.id); else h.add(c.id);
                  setLayout({ hidden: [...h] });
                }}>{c.header}</DropdownMenuCheckboxItem>
              ))}
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => { setDragWidths({}); setLayout({ hidden: undefined, widths: undefined }); }}>Reset layout</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          {props.exportName !== false && <Button variant="ghost" size="sm" onClick={doExport} loading={exporting}><Download /> Export</Button>}
        </div>
      </div>

      {selectable && selected.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-1.5 border-b bg-accent-soft text-sm" role="region" aria-label="Bulk actions">
          <span className="font-medium text-accent tabular">{selected.size} selected</span>
          {props.bulkActions?.([...selected.values()], () => setSelected(new Map()))}
          <Button variant="ghost" size="sm" className="ml-auto" onClick={() => setSelected(new Map())}>Clear selection</Button>
        </div>
      )}

      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm" style={{ tableLayout: Object.keys(widths).length ? "fixed" : "auto" }}>
          <thead>
            <tr className="border-b bg-muted/40 text-left">
              {renderExpanded && <th className="w-8" aria-label="Expand" />}
              {selectable && (
                <th className="w-9 pl-3">
                  <Checkbox aria-label="Select all rows on this page" checked={allOnPage ? true : someOnPage ? "indeterminate" : false}
                    onCheckedChange={(on) => {
                      const m = new Map(selected);
                      rows.forEach((r) => (on ? m.set(rowKey(r), r) : m.delete(rowKey(r))));
                      setSelected(m);
                    }} />
                </th>
              )}
              {visible.map((c) => {
                const idx = c.sortKey ? state.sort.findIndex((s) => s.key === c.sortKey) : -1;
                const s = idx >= 0 ? state.sort[idx] : undefined;
                return (
                  <th key={c.id} scope="col" style={{ width: widths[c.id] ?? c.width, minWidth: c.minWidth }}
                    aria-sort={s ? (s.desc ? "descending" : "ascending") : c.sortKey ? "none" : undefined}
                    className={cn("relative h-8 px-3 text-xs font-medium text-fg-muted whitespace-nowrap select-none", c.align === "right" && "text-right")}>
                    {c.sortKey ? (
                      <button type="button" className="inline-flex items-center gap-1 hover:text-fg" title="Click to sort; Shift-click to add to a multi-column sort"
                        onClick={(e) => setState({ sort: nextSort(state.sort, c.sortKey!, e.shiftKey) })}>
                        {c.header}
                        {s && (s.desc ? <ArrowDown className="size-3" aria-hidden /> : <ArrowUp className="size-3" aria-hidden />)}
                        {s && state.sort.length > 1 && <span className="text-2xs tabular text-fg-subtle">{idx + 1}</span>}
                      </button>
                    ) : c.header}
                    <span role="separator" aria-orientation="vertical" aria-label={`Resize ${c.header} column`} onPointerDown={(e) => startResize(e, c)}
                      className="absolute right-0 top-1 bottom-1 w-1.5 cursor-col-resize border-r border-transparent hover:border-border-strong" />
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {query.isLoading ? (
              Array.from({ length: 8 }).map((_, i) => (
                <tr key={i} className="border-b last:border-0" aria-hidden>
                  {Array.from({ length: colCount }).map((__, j) => <td key={j} className="px-3 py-2"><Skeleton className="h-3.5 w-[70%]" /></td>)}
                </tr>
              ))
            ) : query.isError ? (
              <tr><td colSpan={colCount}><ErrorState error={query.error} retry={() => query.refetch()} /></td></tr>
            ) : rows.length === 0 ? (
              <tr><td colSpan={colCount}>
                {!isDefault
                  ? <EmptyState variant="no-match" action={<Button size="sm" onClick={() => setSp(writeTableState(sp, { ...state, page: 1, q: "", filters: df }, filterKeys, defaults), { replace: true })}>Clear filters</Button>} />
                  : <EmptyState variant={props.emptyVariant ?? "no-records"} title={props.emptyTitle}>{props.emptyBody}</EmptyState>}
              </td></tr>
            ) : (
              rows.map((r) => {
                const k = rowKey(r);
                const isOpen = expanded.has(k);
                return (
                  <Fragment key={k}>
                    <tr className={cn("border-b last:border-0 hover:bg-muted/40", props.onRowClick && "cursor-pointer", selected.has(k) && "bg-accent-soft/50")}
                      onClick={(e) => {
                        if ((e.target as HTMLElement).closest("a,button,input,[role=checkbox]")) return;
                        props.onRowClick?.(r);
                      }}>
                      {renderExpanded && (
                        <td className="pl-2">
                          <button type="button" aria-expanded={isOpen} aria-label={isOpen ? "Collapse row" : "Expand row"} className="rounded p-0.5 text-fg-subtle hover:bg-muted hover:text-fg"
                            onClick={() => setExpanded((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n; })}>
                            <ChevronRight className={cn("size-4 transition-transform", isOpen && "rotate-90")} />
                          </button>
                        </td>
                      )}
                      {selectable && (
                        <td className="pl-3">
                          <Checkbox aria-label="Select row" checked={selected.has(k)} onCheckedChange={(on) => setSelected((m) => { const n = new Map(m); if (on) n.set(k, r); else n.delete(k); return n; })} />
                        </td>
                      )}
                      {visible.map((c) => (
                        <td key={c.id} className={cn("px-3 py-1.5 align-middle overflow-hidden text-ellipsis", c.align === "right" && "text-right tabular")}>{c.cell(r)}</td>
                      ))}
                    </tr>
                    {isOpen && renderExpanded && <tr className="border-b bg-muted/30"><td colSpan={colCount} className="px-4 py-3">{renderExpanded(r)}</td></tr>}
                  </Fragment>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-t text-xs text-fg-muted">
        <span className="tabular" aria-live="polite">
          {query.isLoading ? "Loading…" : total === 0 ? "0 records" : `${formatNumber((state.page - 1) * state.pageSize + 1)}–${formatNumber(Math.min(total, state.page * state.pageSize))} of ${formatNumber(total)}`}
        </span>
        <div className="flex items-center gap-2">
          <label className="flex items-center gap-1.5">
            Rows
            <Select className="h-6 w-auto text-xs py-0" value={state.pageSize} onChange={(e) => { const n = Number(e.target.value); setLayout({ pageSize: n }); setState({ pageSize: n }); }}>
              {[25, 50, 100, 250].map((n) => <option key={n} value={n}>{n}</option>)}
            </Select>
          </label>
          <Button variant="ghost" size="icon" aria-label="Previous page" disabled={state.page <= 1} onClick={() => setState({ page: state.page - 1 }, { keepPage: true })}><ChevronLeft /></Button>
          <span className="tabular">Page {state.page} of {pages}</span>
          <Button variant="ghost" size="icon" aria-label="Next page" disabled={state.page >= pages} onClick={() => setState({ page: state.page + 1 }, { keepPage: true })}><ChevronRight /></Button>
        </div>
      </div>

      <Dialog open={saveOpen} onOpenChange={setSaveOpen} title="Save view" size="sm" description="Stores the current filters, search and sort order."
        footer={<><Button onClick={() => setSaveOpen(false)}>Cancel</Button><Button variant="primary" disabled={!viewName.trim()} loading={saveView.isPending} onClick={() => saveView.mutate()}>Save</Button></>}>
        <div className="space-y-3">
          <Field label="Name" required>{(id) => <Input id={id} value={viewName} onChange={(e) => setViewName(e.target.value)} maxLength={128} autoFocus />}</Field>
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={viewShared} onCheckedChange={(v) => setViewShared(v === true)} /> Share with all users</label>
        </div>
      </Dialog>
    </div>
  );
}

function TextFilter({ def, value, onCommit }: { def: FilterDef; value: string; onCommit: (v: string) => void }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return (
    <Input aria-label={def.label} placeholder={def.placeholder ?? def.label} value={v} className="h-7 w-36 text-xs"
      onChange={(e) => setV(e.target.value)} onBlur={() => v !== value && onCommit(v)} onKeyDown={(e) => e.key === "Enter" && onCommit(v)} />
  );
}
