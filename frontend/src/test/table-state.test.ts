import { describe, expect, it } from "vitest";
import { formatSort, nextSort, parseSort, parseTableState, toApiParams, writeTableState } from "@/components/table/state";

describe("table URL state", () => {
  const keys = ["state", "severity"];

  it("applies defaults only when the URL carries no table state", () => {
    const s = parseTableState(new URLSearchParams(""), keys, { sort: "-last_detected_at", filters: { state: "active" } });
    expect(s.filters).toEqual({ state: "active" });
    expect(formatSort(s.sort)).toBe("-last_detected_at");
    const deep = parseTableState(new URLSearchParams("severity=critical&page=3"), keys, { filters: { state: "active" } });
    expect(deep.filters).toEqual({ severity: "critical" });
    expect(deep.page).toBe(3);
  });

  it("round-trips through the query string and preserves unrelated params", () => {
    const prev = new URLSearchParams("evidence=42&severity=warning");
    const state = { page: 2, pageSize: 100, sort: parseSort("-severity,title"), q: "esx", filters: { state: "active", severity: "critical" } };
    const sp = writeTableState(prev, state, keys);
    expect(sp.get("evidence")).toBe("42");
    expect(sp.get("sort")).toBe("-severity,title");
    expect(parseTableState(sp, keys)).toEqual(state);
    expect(toApiParams(state, { format: undefined })).toMatchObject({ state: "active", severity: "critical", q: "esx", sort: "-severity,title", page: 2, page_size: 100 });
  });

  it("cycles single sort and builds multi-column sort with shift", () => {
    let s = nextSort([], "title", false);
    expect(formatSort(s)).toBe("title");
    s = nextSort(s, "title", false);
    expect(formatSort(s)).toBe("-title");
    expect(nextSort(s, "title", false)).toEqual([]);
    s = nextSort(parseSort("-severity"), "title", true);
    expect(formatSort(s)).toBe("-severity,title");
    s = nextSort(s, "title", true);
    expect(formatSort(s)).toBe("-severity,-title");
    expect(formatSort(nextSort(s, "title", true))).toBe("-severity");
    expect(formatSort(nextSort(s, "ref", false))).toBe("ref");
  });
});
