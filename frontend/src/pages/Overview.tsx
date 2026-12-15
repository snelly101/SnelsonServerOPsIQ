import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, Plug } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { StateBar, TrendChart, type TrendRow } from "@/components/charts/TrendChart";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Select } from "@/components/ui/input";
import { Card, CardHeader, InfoTip, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { AssuranceBadge, CHECK_STATES, StateCount, StatusBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useSummary } from "@/lib/queries";
import type { MatrixRow, Summary } from "@/lib/types";
import { cn, formatDate, formatNumber } from "@/lib/utils";

const STATE_ORDER = [
  { key: "healthy", label: "Healthy", color: "--ok" }, { key: "warning", label: "Warning", color: "--warn" },
  { key: "critical", label: "Critical", color: "--crit" }, { key: "unknown", label: "Unknown", color: "--unknown" },
  { key: "stale", label: "Stale", color: "--stale" },
];

interface TrendsResponse { since: string; series: Record<string, { day: string; value: number | null; detail: any }[]>; methodology: Record<string, string> }

/** Pivot the per-key series into one row per day (missing values stay undefined). */
function pivot(series: TrendsResponse["series"], keys: Record<string, string>, detail?: { from: string; pick: (d: any) => Record<string, number | null> }): TrendRow[] {
  const byDay = new Map<string, TrendRow>();
  for (const [out, src] of Object.entries(keys)) {
    for (const p of series[src] ?? []) {
      const row = byDay.get(p.day) ?? { day: p.day };
      row[out] = p.value;
      if (detail && src === detail.from) Object.assign(row, detail.pick(p.detail ?? {}));
      byDay.set(p.day, row);
    }
  }
  return [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day));
}

function HealthCard({ s }: { s: Summary }) {
  const h = s.health;
  const total = STATE_ORDER.reduce((a, o) => a + (h.checks[o.key as keyof typeof h.checks] ?? 0), 0);
  return (
    <Card>
      <CardHeader title="Infrastructure health" info={h.method} description="Technical state of the monitored platforms"
        actions={<Link to="/daily-checks" className="text-xs text-accent hover:underline inline-flex items-center gap-0.5">Daily checks <ArrowUpRight className="size-3" aria-hidden /></Link>} />
      <div className="p-3.5">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <StatusBadge state={total === 0 ? "unknown" : h.state} className="text-sm px-2 py-0.5" />
          {total === 0 ? (
            <span className="text-sm text-fg-muted">No checks have been evaluated yet, so health cannot be stated.</span>
          ) : (
            <span className="text-sm text-fg-muted">
              Pass rate <span className="font-semibold text-fg tabular">{h.pass_rate.pct === null ? "n/a" : `${h.pass_rate.pct}%`}</span>
              <span className="tabular"> ({h.pass_rate.healthy} of {h.pass_rate.assessed} assessed)</span>
              {h.pass_rate.not_assessed > 0 && <span className="text-stale font-medium"> · {h.pass_rate.not_assessed} not assessed</span>}
            </span>
          )}
        </div>
        <StateBar counts={h.checks} order={STATE_ORDER} className="mt-3" />
        <ul className="mt-2.5 flex flex-wrap gap-x-4 gap-y-1">
          {STATE_ORDER.map((o) => (
            <li key={o.key}>
              <Link to={`/daily-checks?state=${o.key}`} className="inline-flex items-center gap-1.5 text-xs hover:underline">
                <StateCount state={o.key} count={h.checks[o.key as keyof typeof h.checks] ?? 0} /> <span className="text-fg-muted">{o.label}</span>
              </Link>
            </li>
          ))}
          {(h.checks.not_applicable ?? 0) > 0 && <li className="text-xs text-fg-subtle tabular">{h.checks.not_applicable} not applicable</li>}
        </ul>
      </div>
    </Card>
  );
}

function AssuranceCard({ s }: { s: Summary }) {
  const a = s.assurance;
  const c = a.completeness;
  return (
    <Card>
      <CardHeader title="Data assurance" description="Whether the data behind these results is complete and current"
        info="Independent of infrastructure health. Infrastructure can look healthy while data assurance is incomplete - in that case results cannot be fully trusted."
        actions={<Link to="/daily-assurance" className="text-xs text-accent hover:underline inline-flex items-center gap-0.5">Daily assurance <ArrowUpRight className="size-3" aria-hidden /></Link>} />
      <div className="p-3.5">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <AssuranceBadge status={a.status} className="text-sm px-2 py-0.5" />
          <span className="text-sm text-fg-muted">
            Collection completeness <span className="font-semibold text-fg tabular">{c.pct === null ? "n/a" : `${c.pct}%`}</span>
            <span className="tabular"> ({c.usable} of {c.total} data categories usable)</span> <InfoTip>{c.method}</InfoTip>
          </span>
        </div>
        <ul className="mt-3 flex flex-wrap gap-1.5">
          {Object.entries(a.by_status).length === 0 && <li className="text-xs text-fg-subtle">No data categories are scheduled for collection yet.</li>}
          {Object.entries(a.by_status).map(([st, n]) => (
            <li key={st}>
              <Link to={`/daily-assurance?status=${st}`} className="inline-flex items-center gap-1.5 rounded border border-border px-1.5 py-0.5 hover:bg-muted">
                <AssuranceBadge status={st} short className="bg-transparent px-0" /> <span className="text-xs font-medium tabular">{n}</span>
              </Link>
            </li>
          ))}
        </ul>
        <p className="mt-2.5 text-xs text-fg-muted">
          Last successful global collection:{" "}
          {s.collection.instances_enabled === 0 ? "no integrations enabled" : <RelativeTime value={s.collection.last_global_success_at} empty="not yet complete for every integration" />}
        </p>
      </div>
    </Card>
  );
}

function Matrix({ rows }: { rows: MatrixRow[] }) {
  const { can } = useAuth();
  return (
    <Card>
      <CardHeader title="Integration health" description="Per platform: instances, discovered assets, check results, collection times and data assurance" />
      {rows.length === 0 ? (
        <EmptyState variant="no-records" title="No integrations configured"
          action={can("integrations.write") ? <Link to="/admin/integrations" className="inline-flex items-center gap-1.5 text-xs font-medium text-accent hover:underline"><Plug className="size-3.5" /> Configure an integration</Link> : undefined}>
          S.A.M. only shows information collected from connected platforms. Nothing is displayed until an integration has been configured and collected.
        </EmptyState>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b bg-muted/40 text-left text-xs text-fg-muted [&>th]:px-3 [&>th]:h-8 [&>th]:font-medium [&>th]:whitespace-nowrap">
                <th scope="col">Integration</th><th scope="col" className="text-right">Instances</th><th scope="col" className="text-right">Assets</th>
                <th scope="col">Checks</th><th scope="col">Open issues</th><th scope="col">Last attempt</th><th scope="col">Last success</th><th scope="col">Next collection</th><th scope="col">Data assurance</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.type_key} className="border-b last:border-0 hover:bg-muted/40">
                  <th scope="row" className="px-3 py-1.5 text-left font-medium whitespace-nowrap">
                    <Link to={`/daily-checks?integration=${r.type_key}`} className="hover:underline">{r.display_name}</Link>
                  </th>
                  <td className="px-3 text-right tabular">{r.instances}</td>
                  <td className="px-3 text-right tabular">{formatNumber(r.assets)}</td>
                  <td className="px-3">
                    <Link to={`/daily-checks?integration=${r.type_key}`} className="inline-flex items-center gap-2.5" aria-label={`${r.display_name} checks`}>
                      {(["healthy", "warning", "critical", "unknown", "stale"] as const).map((k) => <StateCount key={k} state={k} count={r[k]} />)}
                    </Link>
                  </td>
                  <td className="px-3">
                    <Link to={`/issues?state=active&acknowledged=false&integration_type=${r.type_key}`} className="inline-flex items-center gap-2.5" aria-label={`${r.display_name} open issues not yet acknowledged`}
                      title={(r as any).issues_acknowledged ? `${(r as any).issues_acknowledged} acknowledged issue(s) not shown` : undefined}>
                      <StateCount state="critical" count={r.issues_critical} /><StateCount state="warning" count={r.issues_warning} />
                    </Link>
                  </td>
                  <td className="px-3 text-xs"><RelativeTime value={r.last_attempt_at} /></td>
                  <td className={cn("px-3 text-xs", !r.last_success_at && "text-crit")}><RelativeTime value={r.last_success_at} empty="never (one or more instances)" /></td>
                  <td className="px-3 text-xs"><RelativeTime value={r.next_run_at} empty="not scheduled" /></td>
                  <td className="px-3"><Link to={`/daily-assurance?type=${r.type_key}`}><AssuranceBadge status={r.assurance_status} short /></Link></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

const SECTION_QUESTIONS: Record<string, string> = {
  backup: "Are backups successful?", endpoint_security: "Are endpoints protected?", device_compliance: "Are devices compliant and up to date?",
  endpoint_management: "Are devices checking in?", vmware: "Is the virtual infrastructure healthy?", firewalls: "Are firewalls healthy?",
  identity: "Is identity healthy?", microsoft_365: "Are Microsoft 365 services healthy?",
};
const SECTION_TYPES: Record<string, string> = {
  backup: "veeam_vbr", endpoint_security: "trend_vision_one", device_compliance: "microsoft_intune", endpoint_management: "ninjaone",
  vmware: "vmware_vcenter", firewalls: "watchguard_cloud,fortinet_fortigate", identity: "microsoft_entra", microsoft_365: "microsoft_365",
};

function Sections({ s }: { s: Summary }) {
  return (
    <Card>
      <CardHeader title="Operational areas" description="Each answer is shown with its data assurance; an area without a connected source is never shown as healthy" />
      <ul className="grid sm:grid-cols-2 xl:grid-cols-4 divide-y sm:divide-y-0 [&>li]:border-b [&>li]:border-r">
        {Object.entries(s.sections).map(([key, sec]) => (
          <li key={key} className="p-3 min-w-0">
            <div className="text-xs text-fg-muted truncate">{SECTION_QUESTIONS[key] ?? sec.label}</div>
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
              <StatusBadge state={sec.configured ? sec.state : "not_configured"} />
              {sec.configured && <AssuranceBadge status={sec.assurance_status} short compact />}
            </div>
            {sec.configured ? (
              <div className="mt-1.5 text-xs text-fg-muted tabular">
                <Link className="hover:underline" to={`/daily-checks?integration=${SECTION_TYPES[key]}`}>
                  {sec.pass_rate.pct === null ? "No assessed checks" : `${sec.pass_rate.pct}% of ${sec.pass_rate.assessed} checks pass`}
                </Link>
                {sec.pass_rate.not_assessed > 0 && <span className="text-stale"> · {sec.pass_rate.not_assessed} not assessed</span>}
                {" · "}
                <Link className="hover:underline" to={`/issues?state=active&acknowledged=false&integration_type=${SECTION_TYPES[key]}`}>{sec.open_issues} open issue{sec.open_issues === 1 ? "" : "s"}</Link>
                {(sec as any).acknowledged_issues > 0 && <span className="text-fg-subtle"> · {(sec as any).acknowledged_issues} acknowledged not shown</span>}
              </div>
            ) : (
              <div className="mt-1.5 text-xs text-fg-subtle">No {sec.label.toLowerCase()} integration is connected, so this cannot be answered.</div>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Trends() {
  const [days, setDays] = useState(30);
  const q = useQuery<TrendsResponse>({ queryKey: ["/dashboard/trends", days], queryFn: () => api.get("/dashboard/trends", { days }), staleTime: 5 * 60_000 });
  const s = q.data?.series ?? {};
  const m = q.data?.methodology ?? {};
  const rows = useMemo(() => ({
    health: pivot(s, { pass: "check_pass_rate" }, { from: "check_pass_rate", pick: (d) => ({ not_assessed: d.not_assessed ?? null, assessed: d.assessed ?? null }) }),
    issues: pivot(s, { critical: "issues_critical", warning: "issues_warning" }),
    flow: pivot(s, { opened: "issues_new_today", resolved: "issues_resolved_today" }),
    backup: pivot(s, { pass: "section_pass_rate:backup" }, { from: "section_pass_rate:backup", pick: (d) => ({ not_assessed: d.not_assessed ?? null }) }),
    compliance: pivot(s, { pass: "section_pass_rate:device_compliance" }, { from: "section_pass_rate:device_compliance", pick: (d) => ({ not_assessed: d.not_assessed ?? null }) }),
    security: pivot(s, { pass: "section_pass_rate:endpoint_security" }, { from: "section_pass_rate:endpoint_security", pick: (d) => ({ not_assessed: d.not_assessed ?? null }) }),
    missing: pivot(s, { missing: "inventory_missing", stale: "checks_stale" }),
    collection: pivot(s, { success: "collection_success_rate", completeness: "collection_completeness" }),
  }), [s]);
  const notAssessed = (row: any) => row.not_assessed ? <div className="mt-1 text-stale">{row.not_assessed} check(s) not assessed (unknown/stale) — excluded from the rate</div> : null;
  const sectionInfo = (area: string) => `Share of ${area} checks that are healthy: healthy ÷ (healthy + warning + critical). Unknown or stale checks are excluded from the rate and shown in the tooltip as "not assessed". This is a check pass rate, not a per-job or per-device success percentage.`;

  return (
    <section aria-labelledby="trends-h">
      <div className="flex items-center justify-between mb-2">
        <h2 id="trends-h" className="text-sm font-semibold">Trends</h2>
        <label className="flex items-center gap-2 text-xs text-fg-muted">Period
          <Select className="h-7 w-auto text-xs" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[7, 30, 90, 365].map((d) => <option key={d} value={d}>{d} days</option>)}
          </Select>
        </label>
      </div>
      {q.isLoading ? <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-4">{Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-56" />)}</div>
        : q.isError ? <Card><ErrorState error={q.error} retry={() => q.refetch()} /></Card>
        : (
          <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-4">
            <TrendChart title="Operational health" unit="%" domain={[0, 100]} rows={rows.health} to="/daily-checks" extraTooltip={notAssessed}
              info={m.check_pass_rate} series={[{ key: "pass", label: "Check pass rate", color: "--ok" }]} />
            <TrendChart title="Critical and warning issues" rows={rows.issues} to="/issues?state=active"
              info="Open issues by technical severity at the time daily statistics were recorded. Acknowledged, ticketed and accepted-risk issues are still counted."
              series={[{ key: "critical", label: "Critical", color: "--crit" }, { key: "warning", label: "Warning", color: "--warn" }]} />
            <TrendChart title="New versus resolved issues" kind="bar" rows={rows.flow} to="/issues?state=resolved&classification=resolved_today"
              info="Issues first opened, and issues technically resolved, on each operational day."
              series={[{ key: "opened", label: "New", color: "--info" }, { key: "resolved", label: "Resolved", color: "--ok" }]} />
            <TrendChart title="Data collection reliability" unit="%" domain={[0, 100]} rows={rows.collection} to="/daily-assurance"
              info={<>{m.collection_success_rate}<br /><br />Completeness: {m.collection_completeness}</>}
              series={[{ key: "success", label: "Run success rate", color: "--accent" }, { key: "completeness", label: "Completeness", color: "--stale", dashed: true }]} />
            <TrendChart title="Backup checks passing" unit="%" domain={[0, 100]} rows={rows.backup} to="/daily-checks?integration=veeam_vbr" extraTooltip={notAssessed}
              info={sectionInfo("backup (Veeam)")} series={[{ key: "pass", label: "Backup check pass rate", color: "--ok" }]} />
            <TrendChart title="Endpoint compliance checks passing" unit="%" domain={[0, 100]} rows={rows.compliance} to="/daily-checks?integration=microsoft_intune" extraTooltip={notAssessed}
              info={sectionInfo("device compliance (Intune)")} series={[{ key: "pass", label: "Compliance check pass rate", color: "--ok" }]} />
            <TrendChart title="Security protection checks passing" unit="%" domain={[0, 100]} rows={rows.security} to="/daily-checks?integration=trend_vision_one" extraTooltip={notAssessed}
              info={sectionInfo("endpoint security (Trend Vision One)")} series={[{ key: "pass", label: "Protection check pass rate", color: "--ok" }]} />
            <TrendChart title="Missing devices and stale checks" rows={rows.missing} to="/assets/changes?change_type=missing"
              info="Missing: inventory records that disappeared from a source in the preceding 24 hours (flagged, never deleted). Stale: checks whose data was too old to evaluate."
              series={[{ key: "missing", label: "Records gone missing (24h)", color: "--warn" }, { key: "stale", label: "Stale checks", color: "--stale" }]} />
          </div>
        )}
    </section>
  );
}

export function Overview() {
  const { data: s, isLoading, isError, error, refetch } = useSummary();
  if (isLoading) {
    return (
      <>
        <PageHeader title="Operations Overview" />
        <div className="grid gap-3 lg:grid-cols-2"><Skeleton className="h-36" /><Skeleton className="h-36" /></div>
        <div className="mt-3 grid gap-3 grid-cols-2 md:grid-cols-4 xl:grid-cols-7">{Array.from({ length: 14 }).map((_, i) => <Skeleton key={i} className="h-[74px]" />)}</div>
      </>
    );
  }
  if (isError || !s) return (<><PageHeader title="Operations Overview" /><Card><ErrorState error={error} retry={() => refetch()} /></Card></>);
  const i = s.issues;
  const h = s.health.checks;
  // Tiles count what still needs someone's attention: issues nobody has acknowledged. Acknowledged
  // issues stay open and keep their severity; the health banner above still reflects all of them.
  const u: Record<string, number> = (i as any).unack ?? { critical: i.critical, warning: i.warning, new_today: i.new_today, recurring: i.recurring, without_ticket: i.without_ticket };
  const na: Record<string, number> = (s.health as any).needing_attention ?? { critical: h.critical, warning: h.warning, acknowledged: 0 };
  const ackSub = (n: number) => (n > 0 ? `${n} acknowledged not shown` : "none acknowledged");
  const ch = s.inventory_changes_24h;
  const noIntegrations = s.collection.instances_total === 0;
  return (
    <>
      <PageHeader title="Operations Overview"
        description={<>Operational day {formatDate(s.operational_date)} · updated <RelativeTime value={s.generated_at} /></>} />
      <div className="grid gap-3 lg:grid-cols-2">
        <HealthCard s={s} />
        <AssuranceCard s={s} />
      </div>

      <section aria-label="Summary metrics" className="mt-3 grid gap-3 grid-cols-2 md:grid-cols-4 xl:grid-cols-7">
        <StatTile label="Critical issues" value={u.critical} tone={u.critical ? "crit" : "default"} to="/issues?state=active&severity=critical&acknowledged=false" sub={ackSub(i.critical - u.critical)} />
        <StatTile label="Warning issues" value={u.warning} tone={u.warning ? "warn" : "default"} to="/issues?state=active&severity=warning&acknowledged=false" sub={ackSub(i.warning - u.warning)} />
        <StatTile label="New issues today" value={u.new_today} to="/issues?state=active&classification=new&acknowledged=false" sub={ackSub(i.new_today - u.new_today)} />
        <StatTile label="Recurring issues" value={u.recurring} to="/issues?state=active&classification=recurring&acknowledged=false" sub={i.recurring - u.recurring > 0 ? ackSub(i.recurring - u.recurring) : "previously resolved, returned"} />
        <StatTile label="Resolved today" value={i.resolved_today} tone={i.resolved_today ? "ok" : "default"} to="/issues?state=resolved&classification=resolved_today" sub="verified by collection or audited" />
        <StatTile label="Issues without ticket" value={u.without_ticket} tone={u.without_ticket ? "warn" : "default"} to="/issues?state=active&has_ticket=false&acknowledged=false" sub={i.without_ticket - u.without_ticket > 0 ? ackSub(i.without_ticket - u.without_ticket) : `${i.with_ticket} with a ticket reference`} />
        <StatTile label="Accepted risks" value={i.accepted_risk} to="/issues?state=active&workflow=accepted_risk" sub="still open, still counted" />
        <StatTile label="Successful checks" value={h.healthy} tone={h.healthy ? "ok" : "default"} to="/daily-checks?state=healthy" />
        <StatTile label="Failed checks" value={na.critical + na.warning} tone={na.critical ? "crit" : na.warning ? "warn" : "default"} to="/daily-checks?state=critical,warning"
          sub={`${na.critical} critical · ${na.warning} warning${na.acknowledged ? ` · ${na.acknowledged} acknowledged not shown` : ""}`} />
        <StatTile label="Unknown checks" value={h.unknown} tone={h.unknown ? "unknown" : "default"} to="/daily-checks?state=unknown" sub="insufficient data to judge" />
        <StatTile label="Stale data sources" value={s.assurance.stale_sources} tone={s.assurance.stale_sources ? "stale" : "default"} to="/daily-assurance?status=stale,failed,not_collected" sub="stale, failed or never collected" />
        <StatTile label="Collection completeness" value={s.assurance.completeness.pct === null ? "n/a" : `${s.assurance.completeness.pct}%`} to="/daily-assurance"
          sub={`${s.assurance.completeness.usable} of ${s.assurance.completeness.total} categories`} />
        <StatTile label="Managed assets" value={formatNumber(s.assets.total)} to="/assets" sub={`24h: +${ch.created ?? 0} new · ${ch.missing ?? 0} missing`} />
        <StatTile label="Issues in unknown state" value={i.unknown_state} tone={i.unknown_state ? "unknown" : "default"} to="/issues?state=unknown" sub="source data unavailable" />
      </section>

      <div className="mt-3 space-y-3">
        {noIntegrations ? null : <Sections s={s} />}
        <Matrix rows={s.integration_matrix} />
        <Trends />
      </div>
      <p className="mt-4 text-2xs text-fg-subtle">
        Health states: {Object.entries(CHECK_STATES).filter(([k]) => k !== "not_configured").map(([, d]) => d.label).join(" · ")}. Every figure links to the records it counts.
      </p>
    </>
  );
}
