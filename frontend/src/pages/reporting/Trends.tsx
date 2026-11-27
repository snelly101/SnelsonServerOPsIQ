import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { TrendChart, type TrendRow } from "@/components/charts/TrendChart";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Card, CardHeader, PageHeader, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

type Series = Record<string, { day: string; value: number | null; detail: Record<string, any> }[]>;

function pivot(series: Series, keys: Record<string, string>, detailFrom?: string): TrendRow[] {
  const byDay = new Map<string, TrendRow>();
  for (const [out, src] of Object.entries(keys)) {
    for (const p of series[src] ?? []) {
      const row = byDay.get(p.day) ?? { day: p.day };
      row[out] = p.value;
      if (src === detailFrom) { row.not_assessed = p.detail?.not_assessed ?? null; row.assessed = p.detail?.assessed ?? null; }
      byDay.set(p.day, row);
    }
  }
  return [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day));
}

const RANGES = [30, 90, 365];
const SECTIONS: [string, string, string][] = [
  ["backup", "Backup", "veeam_vbr"], ["endpoint_security", "Endpoint security", "trend_vision_one"], ["device_compliance", "Device compliance", "microsoft_intune"],
  ["vmware", "VMware infrastructure", "vmware_vcenter"], ["firewalls", "Firewalls", ""], ["identity", "Identity", "microsoft_entra"],
  ["microsoft_365", "Microsoft 365", "microsoft_365"], ["endpoint_management", "Endpoint management", "ninjaone"],
];

export function Trends() {
  const [sp, setSp] = useSearchParams();
  const days = RANGES.includes(Number(sp.get("days"))) ? Number(sp.get("days")) : 30;
  const q = useQuery<{ since: string; series: Series; methodology: Record<string, string> }>({ queryKey: ["/dashboard/trends", days], queryFn: () => api.get("/dashboard/trends", { days }), staleTime: 5 * 60_000 });
  const s = q.data?.series ?? {};
  const m = q.data?.methodology ?? {};
  const rows = useMemo(() => ({
    health: pivot(s, { pass: "check_pass_rate" }, "check_pass_rate"),
    checks: pivot(s, { healthy: "checks_healthy", warning: "checks_warning", critical: "checks_critical", unknown: "checks_unknown", stale: "checks_stale" }),
    issues: pivot(s, { critical: "issues_critical", warning: "issues_warning" }),
    flow: pivot(s, { opened: "issues_new_today", resolved: "issues_resolved_today" }),
    workflow: pivot(s, { noticket: "issues_without_ticket", accepted: "issues_accepted_risk", recurring: "issues_recurring" }),
    collection: pivot(s, { success: "collection_success_rate", completeness: "collection_completeness" }),
    inventory: pivot(s, { assets: "assets_total" }),
    missing: pivot(s, { missing: "inventory_missing", stale: "checks_stale" }),
  }), [s]);
  const notAssessed = (row: any) => row.not_assessed ? <div className="mt-1 text-stale">{row.not_assessed} check(s) not assessed (unknown/stale) — excluded from the rate</div> : null;
  const sections = SECTIONS.filter(([k]) => (s[`section_pass_rate:${k}`] ?? []).length > 0);
  const empty = q.data && Object.keys(s).length === 0;
  return (
    <>
      <PageHeader title="Operational Trends" description="Daily statistics recorded by OpsIQ. Every series has a stated method; days with no recorded value are left blank rather than interpolated."
        actions={
          <div className="flex rounded border border-border overflow-hidden" role="group" aria-label="Period">
            {RANGES.map((d) => (
              <button key={d} type="button" aria-pressed={days === d} onClick={() => setSp(d === 30 ? {} : { days: String(d) }, { replace: true })}
                className={cn("px-3 h-8 text-sm font-medium border-r last:border-r-0 border-border", days === d ? "bg-accent-soft text-accent" : "bg-surface text-fg-muted hover:bg-muted")}>{d} days</button>
            ))}
          </div>} />
      {q.isLoading ? <div className="grid gap-3 md:grid-cols-2">{Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-64" />)}</div>
        : q.isError ? <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>
        : empty ? <Card><EmptyState variant="no-records" title="No trend history yet">Daily statistics are recorded hourly and with each daily report once integrations are collecting.</EmptyState></Card>
        : (
          <>
            <div className="grid gap-3 md:grid-cols-2">
              <TrendChart height={220} title="Operational health — check pass rate" unit="%" domain={[0, 100]} rows={rows.health} info={m.check_pass_rate} extraTooltip={notAssessed} to="/daily-checks"
                series={[{ key: "pass", label: "Check pass rate", color: "--ok" }]} />
              <TrendChart height={220} title="Checks by state" rows={rows.checks} to="/daily-checks"
                info="Number of enabled checks in each technical state when the daily statistics were recorded. Unknown and stale are shown so incomplete coverage is visible."
                series={[{ key: "healthy", label: "Healthy", color: "--ok" }, { key: "warning", label: "Warning", color: "--warn" }, { key: "critical", label: "Critical", color: "--crit" }, { key: "unknown", label: "Unknown", color: "--unknown" }, { key: "stale", label: "Stale", color: "--stale" }]} />
              <TrendChart height={220} title="Critical and warning issues" rows={rows.issues} to="/issues?state=active"
                info="Open issues by technical severity. Acknowledged, ticketed and accepted-risk issues are still counted."
                series={[{ key: "critical", label: "Critical", color: "--crit" }, { key: "warning", label: "Warning", color: "--warn" }]} />
              <TrendChart height={220} title="New versus resolved issues" kind="bar" rows={rows.flow}
                info="Issues first opened, and issues technically resolved, on each operational day."
                series={[{ key: "opened", label: "New", color: "--info" }, { key: "resolved", label: "Resolved", color: "--ok" }]} />
              <TrendChart height={220} title="Issue handling" rows={rows.workflow} to="/issues?state=active&has_ticket=false"
                info="Outstanding issues with no helpdesk ticket reference, under an accepted risk, and recurring issues."
                series={[{ key: "noticket", label: "Without ticket", color: "--accent" }, { key: "accepted", label: "Accepted risk", color: "--stale" }, { key: "recurring", label: "Recurring", color: "--warn", dashed: true }]} />
              <TrendChart height={220} title="Data collection reliability" unit="%" domain={[0, 100]} rows={rows.collection} to="/daily-assurance"
                info={<>{m.collection_success_rate}<br /><br />Completeness: {m.collection_completeness}</>}
                series={[{ key: "success", label: "Run success rate", color: "--accent" }, { key: "completeness", label: "Completeness", color: "--stale", dashed: true }]} />
              <TrendChart height={220} title="Managed assets" rows={rows.inventory} to="/assets" info="Active canonical assets in the unified inventory." series={[{ key: "assets", label: "Assets", color: "--accent" }]} />
              <TrendChart height={220} title="Missing devices and stale checks" rows={rows.missing} to="/assets/changes?change_type=missing"
                info="Missing: inventory records that disappeared from a source in the preceding 24 hours (flagged, never deleted). Stale: checks whose data was too old to evaluate."
                series={[{ key: "missing", label: "Records gone missing (24h)", color: "--warn" }, { key: "stale", label: "Stale checks", color: "--stale" }]} />
            </div>
            <h2 className="mt-5 mb-2 text-sm font-semibold">Check pass rate by operational area</h2>
            {sections.length === 0 ? <Card><EmptyState variant="no-records" className="py-6">No area has recorded statistics in this period.</EmptyState></Card> : (
              <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
                {sections.map(([k, label, type]) => (
                  <TrendChart key={k} title={label} unit="%" domain={[0, 100]} rows={pivot(s, { pass: `section_pass_rate:${k}` }, `section_pass_rate:${k}`)} extraTooltip={notAssessed}
                    to={type ? `/daily-checks?integration=${type}` : "/daily-checks"} series={[{ key: "pass", label: "Checks passing", color: "--ok" }]}
                    info={`Share of ${label.toLowerCase()} checks that are healthy: healthy ÷ (healthy + warning + critical). This is a check pass rate, not a per-job or per-device success percentage.`} />
                ))}
              </div>
            )}
            <Card className="mt-4">
              <CardHeader title="Methodology" description="How each figure is calculated. No composite or weighted health score is used." />
              <dl className="p-3.5 space-y-2 text-sm">
                {Object.entries(m).map(([k, v]) => <div key={k}><dt className="font-medium">{k.replace(/_/g, " ")}</dt><dd className="text-fg-muted">{v}</dd></div>)}
                <div><dt className="font-medium">not assessed</dt><dd className="text-fg-muted">Checks that were unknown or stale are excluded from pass-rate denominators and always reported alongside the rate (hover a data point).</dd></div>
              </dl>
            </Card>
          </>
        )}
    </>
  );
}
