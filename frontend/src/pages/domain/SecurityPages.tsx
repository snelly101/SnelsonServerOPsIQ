/** Security roll-up pages that are not a single record list: overview and cross-platform coverage. */
import { Link } from "react-router-dom";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Card, CardHeader, PageHeader, Skeleton } from "@/components/ui/misc";
import { AssuranceBadge, StatusBadge } from "@/components/ui/status";
import { useSummary } from "@/lib/queries";
import { formatNumber } from "@/lib/utils";
import { useCoverage } from "../assets/Inventory";
import { IssuesTable } from "./DomainPage";
import { CapabilityPanel, ChecksPanel } from "./panels";
import { ASSET_TYPE_LABELS } from "./shared";

const SECURITY_TYPES = ["trend_vision_one", "microsoft_entra"];
const SECURITY_KEY = /protect|encrypt|mfa|risk|certificate|cert_|alert|complian|tls|firmware|licen[cs]e|subscription|immutab|patch|jail/;

export function SecurityOverview() {
  const summary = useSummary();
  const sections = summary.data?.sections;
  const areas: [string, string][] = [["endpoint_security", "/security/trend-vision-one"], ["identity", "/workplace/entra"], ["device_compliance", "/workplace/intune"], ["firewalls", "/infrastructure/firewalls"], ["backup", "/infrastructure/backup"]];
  return (
    <>
      <PageHeader title="Security Overview"
        description="Security-relevant results from every connected platform: endpoint protection, identity, device compliance, firewalls and coverage gaps. Health and data assurance are shown separately - an area is only healthy when its data is complete and current." />
      {summary.isLoading ? <Skeleton className="h-28" /> : summary.isError ? <ErrorState error={summary.error} retry={() => summary.refetch()} /> : (
        <div className="grid gap-2 md:grid-cols-3 xl:grid-cols-5">
          {areas.map(([key, to]) => {
            const s = sections?.[key];
            if (!s) return null;
            return (
              <Link key={key} to={to} className="rounded-md border border-border bg-surface px-3 py-2.5 hover:border-border-strong hover:bg-muted/40 transition-colors">
                <div className="text-xs text-fg-muted">{s.label}</div>
                {!s.configured ? <div className="mt-1.5 text-sm text-fg-subtle">Not configured - nothing is being assessed</div> : (
                  <>
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5"><StatusBadge state={s.state} /><AssuranceBadge status={s.assurance_status} short /></div>
                    <div className="mt-1.5 text-2xs text-fg-muted tabular">
                      {s.pass_rate.pct === null ? "No checks assessed" : `${s.pass_rate.healthy} of ${s.pass_rate.assessed} assessed checks healthy`}
                      {s.pass_rate.not_assessed > 0 && <> · <span className="text-unknown">{s.pass_rate.not_assessed} not assessed</span></>} · {s.open_issues} open issue{s.open_issues === 1 ? "" : "s"}
                    </div>
                  </>
                )}
              </Link>
            );
          })}
        </div>
      )}
      <div className="mt-4 space-y-4">
        <ChecksPanel title="Security coverage checks" filter={(c) => c.check_key.startsWith("coverage.") && /protect|rmm/.test(c.check_key)}
          emptyText="Coverage checks are evaluated once inventory from both platforms involved has been collected and correlated." />
        <ChecksPanel title="Security-relevant checks across all platforms" filter={(c) => !c.check_key.startsWith("coverage.") && (SECURITY_TYPES.includes(c.integration_type) || SECURITY_KEY.test(c.check_key))} />
        <div>
          <h2 className="mb-2 text-sm font-semibold">Open issues - endpoint security and identity</h2>
          <IssuesTable tableId="security-overview-issues" types={SECURITY_TYPES} />
        </div>
        <CapabilityPanel types={SECURITY_TYPES} onlyLimited />
      </div>
    </>
  );
}

export function SecurityCoverage() {
  const cov = useCoverage();
  const c = cov.data;
  const types = c ? Object.keys(c.totals).sort((a, b) => c.totals[b] - c.totals[a]) : [];
  const sources = c ? Object.keys(c.integration_names).filter((t) => types.some((at) => c.matrix[at]?.[t])) : [];
  return (
    <>
      <PageHeader title="Security Coverage"
        description="Which devices are present in which management and security platform, and the devices that are expected to be covered but are not. Coverage is only asserted when inventory from both platforms is complete and current; otherwise the result is unknown." />
      <div className="space-y-4">
        <ChecksPanel title="Coverage checks" filter={(ck) => ck.check_key.startsWith("coverage.")}
          emptyText="Coverage checks appear once the platforms they compare have been collected. Eligibility (which devices must be covered) is set by each check's applicability rules and by exclusions." />
        <Card>
          <CardHeader title="Presence by asset type and platform" description={c?.note}
            info="Counts of active unified assets with a current record in each platform. Follow a number to list those assets; “missing” lists assets of that type with no record in the platform." />
          {cov.isLoading ? <Skeleton className="m-3 h-40" /> : cov.isError ? <ErrorState error={cov.error} retry={() => cov.refetch()} />
            : types.length === 0 ? <EmptyState variant="no-records" title="No assets in the inventory">Coverage can be shown once device inventory has been collected.</EmptyState> : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead><tr className="border-b text-left text-xs text-fg-muted [&>th]:px-3.5 [&>th]:py-1.5 [&>th]:font-medium">
                    <th>Asset type</th><th className="text-right">Assets</th>{sources.map((s) => <th key={s} className="text-right">{c!.integration_names[s]}</th>)}
                  </tr></thead>
                  <tbody>{types.map((at) => (
                    <tr key={at} className="border-b last:border-0 [&>td]:px-3.5 [&>td]:py-1.5">
                      <td className="font-medium whitespace-nowrap">{ASSET_TYPE_LABELS[at] ?? at}</td>
                      <td className="text-right tabular"><Link className="text-accent hover:underline" to={`/assets?asset_type=${at}`}>{formatNumber(c!.totals[at])}</Link></td>
                      {sources.map((s) => {
                        const n = c!.matrix[at]?.[s] ?? 0;
                        const miss = c!.totals[at] - n;
                        return (
                          <td key={s} className="text-right tabular whitespace-nowrap">
                            {n > 0 ? <Link className="hover:underline" to={`/assets?asset_type=${at}&has=${s}`}>{formatNumber(n)}</Link> : <span className="text-fg-subtle">0</span>}
                            {n > 0 && miss > 0 && <Link className="ml-2 text-2xs text-fg-muted hover:underline" to={`/assets?asset_type=${at}&missing=${s}`}>{formatNumber(miss)} missing</Link>}
                          </td>
                        );
                      })}
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            )}
        </Card>
        <Card>
          <CardHeader title="Common coverage questions" />
          <ul className="grid gap-x-6 gap-y-1.5 p-3.5 text-sm md:grid-cols-2">
            {[
              ["Devices in NinjaOne but missing from Trend Vision One", "/assets?has=ninjaone&missing=trend_vision_one"],
              ["Devices in Trend Vision One but missing from NinjaOne", "/assets?has=trend_vision_one&missing=ninjaone"],
              ["VMware virtual machines without a Trend agent", "/assets?asset_type=virtual_machine&has=vmware_vcenter&missing=trend_vision_one"],
              ["VMware virtual machines without Veeam protection", "/assets?asset_type=virtual_machine&has=vmware_vcenter&missing=veeam_vbr"],
              ["Intune Windows devices missing from NinjaOne", "/assets?asset_type=windows_laptop,windows_desktop&has=microsoft_intune&missing=ninjaone"],
              ["Intune devices missing from Trend Vision One", "/assets?asset_type=windows_laptop,windows_desktop&has=microsoft_intune&missing=trend_vision_one"],
              ["Devices in Trend Vision One but not in any management platform", "/assets?has=trend_vision_one&missing=ninjaone,microsoft_intune"],
            ].map(([label, to]) => <li key={to}><Link className="text-accent hover:underline" to={to}>{label}</Link></li>)}
          </ul>
          <p className="border-t px-3.5 py-2 text-xs text-fg-muted">These lists show presence only. A device that does not need an agent should be given a “no endpoint protection required” exclusion (with reason and owner) on its asset page, which removes it from the coverage check while keeping it visible in assurance reporting.</p>
        </Card>
      </div>
    </>
  );
}
