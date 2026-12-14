import { describe, expect, it } from "vitest";
import { matchCountLine, presenceLabel, sourceWarnings, type MatchSummary, type SourceState } from "@/pages/domain/AssetsMatch";
import { selectionLabel, stockBands } from "@/pages/domain/AssetsStock";

const source = (key: string, label: string, over: Partial<SourceState> = {}): SourceState => ({ key, label, state: "ok", known: true, explanation: "", instances: [label], as_of: null, ...over });
const sources = (over: Partial<Record<"assets" | "entra" | "intune", Partial<SourceState>>> = {}): MatchSummary["sources"] => ({
  assets: source("assets", "Assets", over.assets), entra: source("entra", "Entra ID", over.entra), intune: source("intune", "Intune", over.intune),
});
const summary = (over: Partial<MatchSummary>): MatchSummary => ({
  listed: 0, in_all_three: 0, missing_from_assets: 0, missing_from_entra: 0, missing_from_intune: 0, left_out_by_type: 0, left_out_by_location: 0,
  assets_compared: 0, excluded_types: ["eSIM", "Server", "SIM"], sources: sources(), blocked: null, ...over,
});

describe("the three dots", () => {
  it("says in words what each dot means, and never calls an unread source missing", () => {
    expect(presenceLabel(true, "Intune")).toBe("In Intune");
    expect(presenceLabel(false, "Assets")).toBe("Missing from Assets");
    expect(presenceLabel(null, "Entra ID")).toBe("Not known: Entra ID has not been read");
  });

  it("counts what is listed and what is left unlisted because it is in all three", () => {
    expect(matchCountLine(summary({ listed: 42, in_all_three: 1204, missing_from_assets: 30, missing_from_intune: 15 })))
      .toBe("42 devices are not in all three: 30 missing from Assets, 15 from Intune. 1,204 are in all three and are not listed.");
    expect(matchCountLine(summary({ listed: 1, in_all_three: 1, missing_from_entra: 1 }))).toBe("1 device is not in all three: 1 from Entra ID. 1 is in all three and is not listed.");
    expect(matchCountLine(summary({ listed: 0, in_all_three: 300 }))).toBe("Every compared device is in all three. 300 checked.");
  });

  it("warns when a source is stale, incomplete or unread - and is silent when all is well", () => {
    expect(sourceWarnings(sources())).toEqual([]);
    expect(sourceWarnings(undefined)).toEqual([]);
    const stale = sourceWarnings(sources({ assets: { state: "stale", explanation: "Assets: the latest file was uploaded 9 days ago (a new one is expected every 7 days)" } }));
    expect(stale).toEqual(["The asset list is out of date: the latest file was uploaded 9 days ago (a new one is expected every 7 days). Upload a new one on the Assets integration."]);
    expect(sourceWarnings(sources({ intune: { state: "partial", explanation: "Intune: latest collection was incomplete" } }))[0]).toContain("may simply not have been read");
    expect(sourceWarnings(sources({ entra: { state: "never", known: false, explanation: "no successful collection has completed yet" } }))[0]).toContain("“not known” for every device");
  });
});

describe("the in store and in transit table", () => {
  const columns = [
    { key: "in_store|Prospect House In Store", state: "in_store" as const, label: "Prospect House In Store" },
    { key: "in_store|Harrison House In Store", state: "in_store" as const, label: "Harrison House In Store" },
    { key: "in_transit|In Transit Prospect House", state: "in_transit" as const, label: "In Transit Prospect House" },
  ];
  const states = [{ key: "in_store" as const, label: "In store", total: 9 }, { key: "in_transit" as const, label: "In transit", total: 2 }];

  it("groups the places under an In store and an In transit heading, leaving out a heading with no places", () => {
    expect(stockBands(columns, states)).toEqual([{ key: "in_store", label: "In store", span: 2 }, { key: "in_transit", label: "In transit", span: 1 }]);
    expect(stockBands(columns.slice(0, 2), states)).toEqual([{ key: "in_store", label: "In store", span: 2 }]);
  });

  it("names what a selected number covers", () => {
    expect(selectionLabel("Dell", "Pro 14", columns[0])).toBe("Dell · Pro 14 - Prospect House In Store");
    expect(selectionLabel("Dell", undefined)).toBe("Dell - in store and in transit");
    expect(selectionLabel("Dell", null, columns[2])).toBe("Dell · no sub type - In Transit Prospect House");
    expect(selectionLabel(null, undefined, undefined, "in_store")).toBe("No type - all in store");
    expect(selectionLabel(undefined, undefined, columns[1])).toBe("All types - Harrison House In Store");
  });
});
