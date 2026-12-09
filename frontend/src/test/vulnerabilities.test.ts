import { describe, expect, it } from "vitest";
import { collectionCaveat, countLine, exploitActivityLabel, statusSummary, vulnerabilityEmptyState } from "@/pages/domain/TrendVulnerabilities";
import type { AssuranceItem } from "@/pages/domain/shared";

const item = (status: string, exceptions: AssuranceItem["exceptions"] = []): AssuranceItem =>
  ({ instance_id: "i1", category: "vulnerabilities", status, type_key: "trend_vision_one", exceptions });

describe("Trend vulnerabilities: what an empty list means", () => {
  it("only says there are no high-risk vulnerabilities when the data was collected completely and recently", () => {
    expect(vulnerabilityEmptyState([item("verified")], "servers").title).toBe("No high-risk vulnerabilities");
    expect(vulnerabilityEmptyState([item("warning")], "servers").title).toBe("No high-risk vulnerabilities");
  });

  it("says why there is nothing to show when the collection never ran, failed, is stale or was incomplete", () => {
    expect(vulnerabilityEmptyState([], "servers").title).toBe("Not yet collected");
    expect(vulnerabilityEmptyState([item("not_collected")], "servers").title).toBe("Not yet collected");
    const failed = vulnerabilityEmptyState([item("failed")], "servers");
    expect(failed.variant).toBe("collection-failed");
    expect(String(failed.body)).toContain("Cyber Risk Exposure Management");
    expect(String(failed.body)).toContain("Dashboards & Reports");
    expect(vulnerabilityEmptyState([item("stale")], "servers").title).toContain("cannot be relied on");
    expect(String(vulnerabilityEmptyState([item("partial")], "workstations").body)).toContain("was incomplete");
    for (const state of [[], [item("failed")], [item("stale")], [item("partial")], undefined]) {
      expect(vulnerabilityEmptyState(state, "servers").title).not.toBe("No high-risk vulnerabilities");
    }
  });

  it("does not read as clean while the collection state is unknown", () => {
    expect(String(vulnerabilityEmptyState(undefined, "servers", true).body)).toContain("Checking");
    expect(String(vulnerabilityEmptyState(undefined, "servers").body)).toContain("not confirmation");
  });
});

describe("Trend vulnerabilities: a list that is shown over a collection that is not in good order", () => {
  it("says so, and stays quiet when the collection is fine", () => {
    expect(collectionCaveat([item("verified")])).toBeNull();
    expect(collectionCaveat(undefined)).toBeNull();
    expect(collectionCaveat([item("failed")])).toContain("failed");
    expect(collectionCaveat([item("partial")])).toContain("incomplete");
    expect(collectionCaveat([item("stale")])).toContain("out of date");
  });
});

describe("Trend vulnerabilities: wording", () => {
  it("uses the console's words for exploit activity, which differ from the API's", () => {
    expect(exploitActivityLabel("high")).toEqual({ text: "Actively exploited", tone: "crit" });
    expect(exploitActivityLabel("medium")).toEqual({ text: "High", tone: "warn" });
    expect(exploitActivityLabel("low").text).toBe("Low");
  });

  it("never presents a missing or unrecognised level as low", () => {
    expect(exploitActivityLabel(null)).toEqual({ text: "Not reported", tone: "unknown" });
    expect(exploitActivityLabel(undefined).tone).toBe("unknown");
    expect(exploitActivityLabel("severe")).toEqual({ text: "severe", tone: "unknown" });
  });

  it("summarises the status of the affected devices, most pressing first, with Trend's console names", () => {
    expect(statusSummary({ closed: 2, new: 3, inProgress: 1 })).toBe("3 new · 1 in progress · 2 remediated");
    expect(statusSummary({ accepted: 1, mitigated: 4 })).toBe("1 accepted · 4 mitigated");
    expect(statusSummary({ "not reported": 2, new: 1 })).toBe("1 new · 2 status not reported");
    expect(statusSummary({ deferred: 1 })).toBe("1 deferred");
    expect(statusSummary({})).toBe("—");
  });
});

describe("Trend vulnerabilities: the count above the list", () => {
  it("says how many devices and how many vulnerabilities, in plain words", () => {
    expect(countLine({ devices: 12, vulnerabilities: 30 }, "servers")).toBe("12 servers with 30 high-risk vulnerabilities between them in the current view.");
    expect(countLine({ devices: 1, vulnerabilities: 1 }, "servers")).toBe("1 server with 1 high-risk vulnerability in the current view.");
    expect(countLine({ devices: 1, vulnerabilities: 4 }, "workstations")).toBe("1 workstation with 4 high-risk vulnerabilities in the current view.");
  });
});
