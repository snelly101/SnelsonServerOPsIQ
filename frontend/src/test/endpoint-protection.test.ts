import { describe, expect, it } from "vitest";
import { collectionEmptyState, type AssuranceItem } from "@/pages/domain/shared";
import { componentSummary, componentVerdictText, currencyEmptyState } from "@/pages/domain/TrendAgentCurrency";

const item = (status: string, exceptions: AssuranceItem["exceptions"] = []): AssuranceItem =>
  ({ instance_id: "i1", category: "endpoints", type_key: "trend_vision_one", status, exceptions });

describe("Endpoint Protection: component versions summary", () => {
  it("never counts a component the device did not report as within the allowance", () => {
    // was: "All 2 within N-2" although one of the two had no version at all
    expect(componentSummary(2, 0, 1, 2)).toEqual({ text: "1 of 2 within N-2 · 1 not reported", tone: "unknown" });
    expect(componentSummary(3, 0, 3, 2)).toEqual({ text: "3 not reported", tone: "unknown" });
    expect(componentSummary(5, 2, 1, 0)).toEqual({ text: "2 of 5 beyond N-0 · 1 not reported", tone: "warn" });
  });
  it("says all are within the allowance only when every one was compared", () => {
    expect(componentSummary(33, 0, 0, 2)).toEqual({ text: "All 33 within N-2", tone: "muted" });
    expect(componentSummary(33, null, null, 2).text).toBe("All 33 within N-2");
    expect(componentSummary(33, 4, 0, 2)).toEqual({ text: "4 of 33 beyond N-2", tone: "warn" });
  });
});

describe("Endpoint Protection: an empty list is not 'nothing is out of date' unless the data was collected", () => {
  it("says so only after a usable collection", () => {
    expect(currencyEmptyState([item("verified")]).title).toBe("Nothing is out of date");
    expect(currencyEmptyState([item("verified_with_exceptions")]).title).toBe("Nothing is out of date");
  });
  it("never collected, or no instance at all", () => {
    expect(currencyEmptyState([]).title).toBe("Not yet collected");
    expect(currencyEmptyState([item("not_collected")]).title).toBe("Not yet collected");
  });
  it("failed collection", () => {
    const e = currencyEmptyState([item("verified"), item("failed")]);
    expect(e.variant).toBe("collection-failed");
    expect(e.title).toBeUndefined(); // the variant's own "Data collection has failed"
  });
  it("stale or incomplete collection", () => {
    for (const s of ["stale", "partial"]) {
      const e = currencyEmptyState([item(s)]);
      expect(e.title).toContain("cannot be relied on");
      expect(String(e.body)).toContain("not confirmation");
    }
  });
  it("collection state unknown", () => {
    expect(String(currencyEmptyState(undefined).body)).toContain("not confirmation");
    expect(currencyEmptyState(undefined, true).title).toBe("Nothing listed");
  });
});

describe("record lists: what an empty list means", () => {
  it("keeps the four cases apart", () => {
    expect(collectionEmptyState([], false)).toMatchObject({ title: "No integration configured", collected: false });
    expect(collectionEmptyState([item("not_collected", [{ code: "capability_unsupported", message: "licence needed" }])], true))
      .toMatchObject({ variant: "unsupported", body: "licence needed", collected: false });
    expect(collectionEmptyState([item("failed")], true)).toMatchObject({ variant: "collection-failed", collected: false });
    expect(collectionEmptyState([item("verified")], true)).toEqual({ variant: "no-records", collected: true });
  });
});

describe("Endpoint Protection: the spyware / grayware verdict", () => {
  it("says what was decided and why, in the words of the rule", () => {
    const overdue = componentVerdictText("overdue", "48 hours", 2, "Spyware/Grayware Pattern 2.590.00 (latest 2.605.00): more than 2 versions behind");
    expect(overdue.label).toBe("Out of date");
    expect(overdue.tip).toContain("More than 2 versions behind the latest for more than 48 hours");
    expect(overdue.tip).toContain("Raised as an issue.");
    expect(overdue.tip).toContain("Spyware/Grayware Pattern 2.590.00 (latest 2.605.00)");
    expect(componentVerdictText("recent", "48 hours", 2).label).toBe("Behind – within allowance");
    expect(componentVerdictText("recent", "48 hours", 2).tip).toContain("Not raised as an issue yet.");
    expect(componentVerdictText("offline", "48 hours", 2).tip).toContain("not raised as an issue");
    expect(componentVerdictText("current", "48 hours", 1).tip).toBe("On the latest version, or within 1 version of it.");
  });

  it("never words a device it knows nothing about as up to date", () => {
    const unknown = componentVerdictText("unknown", "48 hours", 2, "its component versions have not been read yet");
    expect(unknown.label).toBe("Not known");
    expect(unknown.tip).toBe("It is not assumed to be up to date. Its component versions have not been read yet.");
    expect(componentVerdictText("none", "48 hours", 2).label).toBe("Not applicable");
    // a verdict this screen does not know is treated as not known, not as fine
    expect(componentVerdictText("something-new" as never, "48 hours", 2).label).toBe("Not known");
  });

  it("names the component versions in the empty state of the component tabs", () => {
    const stale = currencyEmptyState([item("verified"), { ...item("stale"), category: "component_versions" }], false, "components");
    expect(stale.title).toContain("cannot be relied on");
    expect(String(stale.body)).toContain("endpoints or their component versions");
    expect(String(currencyEmptyState([item("verified")], false, "components").body)).toContain("Not known");
    expect(String(currencyEmptyState([item("verified")]).body)).not.toContain("Not known");
  });
});
