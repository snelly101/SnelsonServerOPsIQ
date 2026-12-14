import { describe, expect, it } from "vitest";
import { exemptFromChoices, exemptionSummaryLine, timeLeft } from "@/pages/Exemptions";
import { dateInDays, dateProblem, endOfDay } from "@/pages/domain/exemptions";

const now = new Date(2026, 11, 14, 15, 30);  // 14 December 2026, mid-afternoon, local time

describe("the date an exemption runs to", () => {
  it("offers dates counted in whole days from today", () => {
    expect(dateInDays(0, now)).toBe("2026-12-14");
    expect(dateInDays(7, now)).toBe("2026-12-21");
    expect(dateInDays(30, now)).toBe("2027-01-13");  // across the year end
  });

  it("runs to the end of the chosen day, and must be after today and within a year", () => {
    const end = endOfDay("2026-12-21", now)!;
    expect([end.getFullYear(), end.getMonth(), end.getDate(), end.getHours(), end.getMinutes()]).toEqual([2026, 11, 21, 23, 59]);
    expect(endOfDay("2026-12-14", now)).not.toBeNull();  // later today still counts as the future...
    expect(dateProblem("2026-12-14", now)).toBeNull();
    expect(endOfDay("2026-12-13", now)).toBeNull();
    expect(dateProblem("2026-12-13", now)).toBe("The end date must be after today.");
    expect(dateProblem("2028-01-01", now)).toBe("An exemption can last a year at most.");
    expect(dateProblem("", now)).toBe("Choose the date the exemption ends.");
    expect(endOfDay("not a date", now)).toBeNull();
    expect(dateProblem(dateInDays(365, now), now)).toBeNull();      // the last day the date field offers
    expect(dateProblem(dateInDays(366, now), now)).not.toBeNull();  // its end is more than 366 days from now
  });
});

describe("the list of every exemption", () => {
  it("says how long each has left, or what became of it", () => {
    expect(timeLeft({ status: "active", days_left: 44.6, expires_at: "x" })).toEqual({ text: "45 days left", tone: "ok" });
    expect(timeLeft({ status: "active", days_left: 5.2, expires_at: "x" })).toEqual({ text: "5 days left", tone: "warn" });
    expect(timeLeft({ status: "active", days_left: 1.4, expires_at: "x" })).toEqual({ text: "1 day left", tone: "warn" });
    expect(timeLeft({ status: "active", days_left: 0.3, expires_at: "x" })).toEqual({ text: "Ends today", tone: "warn" });
    expect(timeLeft({ status: "active", days_left: null, expires_at: null })).toEqual({ text: "No end date", tone: "warn" });
    expect(timeLeft({ status: "expired", days_left: null, expires_at: "x" }).text).toBe("Expired");
    expect(timeLeft({ status: "ended", days_left: null, expires_at: "x" }).text).toBe("Ended early");
  });

  it("offers what the exemptions are exempt from, with how many each, and keeps a choice that no longer matches", () => {
    const options = [{ value: "trend.pattern", label: "Spyware/grayware pattern out of date", count: 12 }, { value: "kind:retired", label: "Every check (retired)", count: 3 }];
    expect(exemptFromChoices(options, undefined)).toEqual([
      { value: "trend.pattern", label: "Spyware/grayware pattern out of date (12)" }, { value: "kind:retired", label: "Every check (retired) (3)" }]);
    expect(exemptFromChoices(options, "kind:retired")).toHaveLength(2);
    expect(exemptFromChoices(options, "kind:test_system")[2]).toEqual({ value: "kind:test_system", label: "test system (0)" });
    expect(exemptFromChoices(undefined, undefined)).toEqual([]);
  });

  it("sums up what is in force", () => {
    expect(exemptionSummaryLine({ active: 0, ending_soon: 0, by_pattern: 2 })).toBe("No device is individually exempt from anything at the moment.");
    expect(exemptionSummaryLine({ active: 1, ending_soon: 0, by_pattern: 0 })).toBe("1 exemption is in force.");
    expect(exemptionSummaryLine({ active: 12, ending_soon: 1, by_pattern: 0 })).toBe("12 exemptions are in force; 1 ends within 14 days.");
    expect(exemptionSummaryLine({ active: 12, ending_soon: 3, by_pattern: 0 })).toBe("12 exemptions are in force; 3 end within 14 days.");
  });
});
