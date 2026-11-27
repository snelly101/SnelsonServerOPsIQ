import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, onUnauthenticated, setCsrfToken } from "@/lib/api";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

describe("api client", () => {
  let fetchMock: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    fetchMock = vi.fn().mockImplementation(async () => json({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    setCsrfToken("tok-123");
  });
  afterEach(() => vi.unstubAllGlobals());

  it("sends the CSRF token on state-changing requests only", async () => {
    await api.get("/issues", { state: "active", q: "" });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/issues?state=active");
    expect(fetchMock.mock.calls[0][1].headers["X-CSRF-Token"]).toBeUndefined();
    for (const m of ["post", "put", "patch", "del"] as const) await api[m]("/x");
    for (const call of fetchMock.mock.calls.slice(1)) expect(call[1].headers["X-CSRF-Token"]).toBe("tok-123");
    expect(fetchMock.mock.calls[1][1].credentials).toBe("same-origin");
  });

  it("surfaces backend error detail and status", async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: "ticket number does not match the configured format" }, 422));
    await expect(api.post("/issues/1/actions", {})).rejects.toMatchObject({ status: 422, message: "ticket number does not match the configured format" });
    fetchMock.mockResolvedValueOnce(json({ detail: [{ loc: ["body", "expires_at"], msg: "Field required" }] }, 422));
    await expect(api.post("/x")).rejects.toThrow("expires_at: Field required");
  });

  it("notifies listeners on 401 so the app returns to sign-in", async () => {
    const fn = vi.fn();
    const off = onUnauthenticated(fn);
    fetchMock.mockResolvedValueOnce(json({ detail: "Not authenticated" }, 401));
    await expect(api.get("/issues")).rejects.toBeInstanceOf(ApiError);
    expect(fn).toHaveBeenCalledOnce();
    off();
  });
});
