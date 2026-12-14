import { describe, expect, it } from "vitest";
import { isReading, latestProblem, scheduleText } from "@/pages/domain/CollectionNote";

const base = { enabled: true, integration_enabled: true, daily_at: null as string | null, interval_minutes: 360 as number | null, timezone: "Europe/London" };
const run = (status: string, finished: string, error: string | null = null) =>
  ({ id: "r", status, trigger: "manual", started_at: finished, finished_at: finished, error_class: error ? "timeout" : null, error_message: error, received_count: 0 });

describe("the last-ran note", () => {
  it("says how the category is scheduled", () => {
    expect(scheduleText({ ...base, daily_at: "10:00" })).toBe("once a day at 10:00 (Europe/London)");
    expect(scheduleText(base)).toBe("every 6 hours");
    expect(scheduleText({ ...base, interval_minutes: 60 })).toBe("every hour");
    expect(scheduleText({ ...base, interval_minutes: 15 })).toBe("every 15 minutes");
    expect(scheduleText({ ...base, interval_minutes: 1440 })).toBe("once a day");
    expect(scheduleText({ ...base, enabled: false, daily_at: "10:00" })).toBe("not scheduled: run it by hand");
    expect(scheduleText({ ...base, integration_enabled: false })).toBe("not scheduled: the integration is disabled");
  });

  it("mentions a failed attempt only while it is the latest word", () => {
    expect(latestProblem({ last_run: null, last_success_at: null })).toBeNull();
    expect(latestProblem({ last_run: run("success", "2026-12-14T10:03:00Z"), last_success_at: "2026-12-14T10:03:00Z" })).toBeNull();
    const failed = latestProblem({ last_run: run("failed", "2026-12-14T12:05:00Z", "took too long."), last_success_at: "2026-12-14T10:03:00Z" });
    expect(failed).toContain("did not succeed: took too long.");
    expect(failed).toContain("The figures below are from the last successful read.");
    expect(latestProblem({ last_run: run("failed", "2026-12-14T09:00:00Z", "x"), last_success_at: "2026-12-14T10:03:00Z" })).toBeNull();
    const never = latestProblem({ last_run: run("failed", "2026-12-14T09:00:00Z", "refused"), last_success_at: null });
    expect(never).toMatch(/did not succeed: refused\.$/);  // a full stop whether or not the message had one
  });

  it("counts a pass in rounds as reading until its last round is done", () => {
    expect(isReading(undefined)).toBe(false);
    expect(isReading({ running: false, more_rounds_due: false })).toBe(false);
    expect(isReading({ running: true, more_rounds_due: false })).toBe(true);
    expect(isReading({ running: false, more_rounds_due: true })).toBe(true);  // between two rounds
  });
});
