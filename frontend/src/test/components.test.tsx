import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DataTable } from "@/components/table/DataTable";
import { EmptyState } from "@/components/ui/empty-state";
import { AssuranceBadge, SeverityBadge, StatusBadge } from "@/components/ui/status";
import { ToastProvider } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { AuthProvider } from "@/lib/auth";

describe("status badges", () => {
  it("always render text and an icon, not colour alone", () => {
    const { container } = render(<><StatusBadge state="stale" /><AssuranceBadge status="unverifiable" /><SeverityBadge severity="critical" compact /></>);
    expect(screen.getByText("Stale")).toBeInTheDocument();
    expect(screen.getByText("Independent verification unavailable")).toBeInTheDocument();
    expect(screen.getByText("Critical")).toHaveClass("sr-only"); // compact keeps an accessible label
    expect(container.querySelectorAll("svg")).toHaveLength(3);
  });
  it("never maps an unrecognised state to healthy", () => {
    render(<StatusBadge state="something_new" />);
    const el = screen.getByText("something_new").closest("[data-status]")!;
    expect(el.className).toContain("text-unknown");
  });
  it("has distinct empty states", () => {
    render(<><EmptyState variant="no-records" /><EmptyState variant="no-match" /><EmptyState variant="collection-failed" /><EmptyState variant="no-permission" /><EmptyState variant="unsupported" /></>);
    for (const t of ["No records", "No results match the current filters", "Data collection has failed", "You do not have access", "Not supported by the source"]) expect(screen.getByText(t)).toBeInTheDocument();
  });
});

function Loc() {
  const l = useLocation();
  return <output data-testid="loc">{l.search}</output>;
}

describe("DataTable", () => {
  afterEach(() => vi.unstubAllGlobals());
  const me = { id: "u", email: "e@example.test", display_name: "E", role: "engineer", preferences: {}, permissions: ["read"], csrf_token: "t", auth_source: "entra" as const, must_change_password: false };

  function setup(initial: string, items: any[] = [{ id: "1", name: "alpha" }], total = 120) {
    const fetchMock = vi.fn(async (url: string) =>
      new Response(JSON.stringify(String(url).startsWith("/api/views") ? [] : { items, total, page: 1, page_size: 50 }), { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(["me"], me);
    render(
      <QueryClientProvider client={qc}><MemoryRouter initialEntries={[initial]}><TooltipProvider><ToastProvider><AuthProvider me={me}>
        <DataTable tableId="t" endpoint="/things" rowKey={(r: any) => r.id} defaultFilters={{ state: "active" }}
          filters={[{ key: "severity", label: "Severity", type: "select", options: [{ value: "critical", label: "Critical" }] }]}
          columns={[{ id: "name", header: "Name", sortKey: "name", cell: (r: any) => r.name }, { id: "ref", header: "Ref", sortKey: "ref", cell: (r: any) => r.id }]} />
        <Loc />
      </AuthProvider></ToastProvider></TooltipProvider></MemoryRouter></QueryClientProvider>,
    );
    const dataCalls = () => fetchMock.mock.calls.map((c) => String(c[0])).filter((u) => u.startsWith("/api/things"));
    return { dataCalls };
  }

  it("requests the page described by the URL (deep link)", async () => {
    const { dataCalls } = setup("/x?severity=critical&sort=-name&page=2&q=esx");
    await screen.findByText("alpha");
    const u = new URL(dataCalls()[0], "http://x");
    expect(Object.fromEntries(u.searchParams)).toMatchObject({ severity: "critical", sort: "-name", page: "2", q: "esx", page_size: "50" });
    expect(u.searchParams.has("state")).toBe(false); // defaults are not forced onto a deep link
  });

  it("writes sorting (incl. shift multi-sort) and filters into the URL and resets the page", async () => {
    const { dataCalls } = setup("/x?page=3");
    await screen.findByText("alpha");
    expect(new URL(dataCalls()[0], "http://x").searchParams.get("state")).toBe("active");
    fireEvent.click(screen.getByRole("button", { name: /^Name/ }));
    await waitFor(() => expect(screen.getByTestId("loc").textContent).toContain("sort=name"));
    expect(screen.getByTestId("loc").textContent).not.toContain("page=3");
    fireEvent.click(screen.getByRole("button", { name: "Ref" }), { shiftKey: true });
    await waitFor(() => expect(screen.getByTestId("loc").textContent).toContain("sort=name%2Cref"));
    fireEvent.change(screen.getByLabelText("Severity"), { target: { value: "critical" } });
    await waitFor(() => expect(screen.getByTestId("loc").textContent).toContain("severity=critical"));
    await waitFor(() => expect(dataCalls().at(-1)).toContain("severity=critical"));
  });

  it("distinguishes 'no records' from 'no match'", async () => {
    setup("/x", [], 0);
    expect(await screen.findByText("No records")).toBeInTheDocument();
  });
  it("shows 'no match' when filters are applied", async () => {
    setup("/x?severity=critical", [], 0);
    expect(await screen.findByText("No results match the current filters")).toBeInTheDocument();
  });
});
