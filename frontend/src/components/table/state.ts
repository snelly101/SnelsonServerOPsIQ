/** URL <-> table state. Everything a table shows is reproducible from the query string (deep links). */
export interface SortSpec { key: string; desc: boolean }
export interface TableState {
  page: number;
  pageSize: number;
  sort: SortSpec[];
  q: string;
  filters: Record<string, string>;
}

export function parseSort(s: string | null | undefined): SortSpec[] {
  return (s ?? "").split(",").map((p) => p.trim()).filter(Boolean).map((p) => ({ key: p.replace(/^[-+]/, ""), desc: p.startsWith("-") }));
}
export function formatSort(sort: SortSpec[]): string {
  return sort.map((s) => (s.desc ? "-" : "") + s.key).join(",");
}

/** Click = sort by this column only (asc -> desc -> none). Shift-click = add/toggle within a multi-column sort. */
export function nextSort(current: SortSpec[], key: string, multi: boolean): SortSpec[] {
  const existing = current.find((s) => s.key === key);
  if (!multi) {
    if (!existing || current.length > 1) return [{ key, desc: false }];
    return existing.desc ? [] : [{ key, desc: true }];
  }
  if (!existing) return [...current, { key, desc: false }].slice(0, 5);
  if (!existing.desc) return current.map((s) => (s.key === key ? { ...s, desc: true } : s));
  return current.filter((s) => s.key !== key);
}

const RESERVED = new Set(["page", "page_size", "sort", "q"]);

export function parseTableState(sp: URLSearchParams, filterKeys: string[], defaults: { sort?: string; pageSize?: number; filters?: Record<string, string> } = {}): TableState {
  const filters: Record<string, string> = {};
  const touched = filterKeys.some((k) => sp.has(k)) || sp.has("q") || sp.has("sort");
  for (const k of filterKeys) {
    const v = sp.get(k);
    if (v !== null && v !== "") filters[k] = v;
    else if (!touched && defaults.filters?.[k] !== undefined) filters[k] = defaults.filters[k];
  }
  const page = Math.max(1, parseInt(sp.get("page") ?? "1", 10) || 1);
  const ps = parseInt(sp.get("page_size") ?? "", 10);
  return {
    page,
    pageSize: ps >= 1 && ps <= 500 ? ps : (defaults.pageSize ?? 50),
    sort: parseSort(sp.has("sort") ? sp.get("sort") : defaults.sort),
    q: sp.get("q") ?? "",
    filters,
  };
}

/** Writes state back into search params, preserving unrelated params (e.g. a side-panel id). */
export function writeTableState(prev: URLSearchParams, state: TableState, filterKeys: string[], defaults: { pageSize?: number } = {}): URLSearchParams {
  const sp = new URLSearchParams(prev);
  for (const k of [...filterKeys, ...RESERVED]) sp.delete(k);
  if (state.page > 1) sp.set("page", String(state.page));
  if (state.pageSize !== (defaults.pageSize ?? 50)) sp.set("page_size", String(state.pageSize));
  sp.set("sort", formatSort(state.sort)); // explicit (even empty) so defaults do not re-apply
  if (state.q) sp.set("q", state.q);
  for (const [k, v] of Object.entries(state.filters)) if (v !== "" && v !== undefined) sp.set(k, v);
  return sp;
}

export function toApiParams(state: TableState, base: Record<string, unknown> = {}): Record<string, unknown> {
  return { ...base, ...state.filters, q: state.q || undefined, sort: formatSort(state.sort) || undefined, page: state.page, page_size: state.pageSize };
}
