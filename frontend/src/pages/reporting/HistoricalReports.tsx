import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { TrendChart, type TrendRow } from "@/components/charts/TrendChart";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { Card, CardHeader, PageHeader } from "@/components/ui/misc";
import { api } from "@/lib/api";
import type { Paged } from "@/lib/types";
import { formatNumber } from "@/lib/utils";
import { QueryBody, SimpleTable } from "../admin/shared";
import { reportColumns, type ReportRow } from "./DailyReports";

const iso = (d: Date) => d.toISOString().slice(0, 10);

export function HistoricalReports() {
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const until = sp.get("until") ?? iso(new Date());
  const since = sp.get("since") ?? iso(new Date(Date.now() - 30 * 86400_000));
  const set = (k: string, v: string) => { const n = new URLSearchParams(sp); if (v) n.set(k, v); else n.delete(k); setSp(n, { replace: true }); };
  const preset = (days: number) => setSp({ since: iso(new Date(Date.now() - days * 86400_000)), until: iso(new Date()) }, { replace: true });
  const q = useQuery<Paged<ReportRow>>({ queryKey: ["/reports", "history", since, until], queryFn: () => api.get("/reports", { since, until, page_size: 500 }), placeholderData: keepPreviousData });
  const items = q.data?.items ?? [];
  // one point per operational day: the latest snapshot of that day (list is newest first)
  const rows = useMemo<TrendRow[]>(() => {
    const byDay = new Map<string, ReportRow>();
    for (const r of items) if (!byDay.has(r.operational_date)) byDay.set(r.operational_date, r);
    return [...byDay.values()].sort((a, b) => a.operational_date.localeCompare(b.operational_date)).map((r) => ({
      day: r.operational_date, critical: r.issues?.critical ?? null, warning: r.issues?.warning ?? null, opened: r.issues?.new_today ?? null,
      resolved: r.issues?.resolved_today ?? null, noticket: r.issues?.without_ticket ?? null, accepted: r.issues?.accepted_risk ?? null,
    }));
  }, [items]);
  const withWarning = items.filter((r) => r.has_data_warning).length;
  return (
    <>
      <PageHeader title="Historical Reports" description="Browse report snapshots by date and compare their headline numbers. Figures are read from the frozen snapshots, so later policy or threshold changes do not alter them." />
      <Card className="mb-3">
        <div className="flex flex-wrap items-end gap-3 p-3">
          <Field label="From">{(id) => <Input id={id} type="date" className="w-40" value={since} max={until} onChange={(e) => set("since", e.target.value)} />}</Field>
          <Field label="To">{(id) => <Input id={id} type="date" className="w-40" value={until} min={since} onChange={(e) => set("until", e.target.value)} />}</Field>
          <div className="flex gap-1.5">{[[7, "7 days"], [30, "30 days"], [90, "90 days"], [365, "1 year"], [1095, "3 years"]].map(([d, l]) => <Button key={d} size="sm" onClick={() => preset(d as number)}>{l}</Button>)}</div>
          <p className="ml-auto text-xs text-fg-muted" aria-live="polite">
            {q.data ? <>{formatNumber(q.data.total)} snapshot{q.data.total === 1 ? "" : "s"}{withWarning > 0 && <> · <span className="text-warn font-medium">{withWarning} generated with missing data</span></>}{q.data.total > items.length && <> · showing the newest {items.length}</>}</> : " "}
          </p>
        </div>
      </Card>
      {rows.length > 1 && (
        <div className="grid gap-3 md:grid-cols-3 mb-3">
          <TrendChart title="Open issues at each cutoff" rows={rows} series={[{ key: "critical", label: "Critical", color: "--crit" }, { key: "warning", label: "Warning", color: "--warn" }]}
            info="Open issues by technical severity as recorded in each day's snapshot. Days without a report are left blank." />
          <TrendChart title="New versus resolved" kind="bar" rows={rows} series={[{ key: "opened", label: "New", color: "--info" }, { key: "resolved", label: "Resolved", color: "--ok" }]}
            info="Issues opened and technically resolved on each operational day, as recorded at the cutoff." />
          <TrendChart title="Without ticket / accepted risk" rows={rows} series={[{ key: "noticket", label: "Without ticket", color: "--accent" }, { key: "accepted", label: "Accepted risk", color: "--stale", dashed: true }]}
            info="Outstanding issues with no helpdesk reference, and issues under an accepted risk, at each cutoff." />
        </div>
      )}
      <Card>
        <CardHeader title="Snapshots in range" />
        <QueryBody q={q}>{() => (
          <SimpleTable<ReportRow> rows={items} rowKey={(r) => r.id} onRowClick={(r) => nav(`/reports/daily/${r.id}`)} emptyVariant="no-match" empty="No report snapshots exist in this date range."
            cols={reportColumns.filter((c) => !c.defaultHidden).map((c) => ({ header: c.header, cell: c.cell, align: c.align === "right" ? "right" as const : undefined }))} />
        )}</QueryBody>
      </Card>
    </>
  );
}
