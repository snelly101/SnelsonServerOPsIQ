import { useQuery } from "@tanstack/react-query";
import { PageHeader } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { api } from "@/lib/api";
import { formatNumber } from "@/lib/utils";
import { AssetTable } from "./AssetTable";

export interface Coverage {
  totals: Record<string, number>; matrix: Record<string, Record<string, number>>; integration_names: Record<string, string>;
  single_source_assets: number; pending_suggestions: number; duplicates: number; note: string;
}
export function useCoverage() {
  return useQuery<Coverage>({ queryKey: ["/assets/coverage"], queryFn: () => api.get("/assets/coverage"), staleTime: 30_000 });
}

export function Inventory() {
  const cov = useCoverage();
  const c = cov.data;
  const total = c ? Object.values(c.totals).reduce((a, b) => a + b, 0) : null;
  const v = (n: number | null | undefined) => (cov.isError ? "—" : n === null || n === undefined ? "…" : formatNumber(n));
  return (
    <>
      <PageHeader title="Unified Inventory"
        description="One canonical asset per device, combining the records each platform holds about it. Search a hostname or serial number to see everything known across all connected sources." />
      <div className="mb-3 grid gap-2 grid-cols-2 md:grid-cols-4">
        <StatTile label="Active assets" value={v(total)} />
        <StatTile label="Seen in one source only" value={v(c?.single_source_assets)} to="/assets/unmatched" info="Assets backed by a single integration. Not necessarily a problem - many device types are only expected in one platform." />
        <StatTile label="Suggested matches awaiting review" value={v(c?.pending_suggestions)} tone={c?.pending_suggestions ? "info" : "default"} to="/assets/correlation" />
        <StatTile label="Possible duplicates" value={v(c?.duplicates)} tone={c?.duplicates ? "warn" : "default"} to="/assets/duplicates" info="Groups of active assets sharing a strong identifier such as a serial number." />
      </div>
      <AssetTable tableId="assets" />
    </>
  );
}

export function Unmatched() {
  return (
    <>
      <PageHeader title="Unmatched Assets"
        description="Assets that only one integration knows about. Either the device genuinely exists in a single platform, it is missing from a platform where it is expected, or its records could not be matched with the current rules." />
      <div className="mb-3 rounded border border-border bg-muted/40 px-3 py-2 text-xs text-fg-muted">
        To investigate: open the asset to see its identifiers, compare with the candidates under Asset Correlation, then link its record to the right asset or adjust the matching rules.
        Use <span className="font-medium text-fg">Present in</span> / <span className="font-medium text-fg">Missing from</span> to focus on one platform. Records are never merged on weak identifiers such as an IP address or user name.
      </div>
      <AssetTable tableId="assets-unmatched" baseParams={{ sources_max: 1 }} exportName="opsiq-unmatched-assets"
        emptyTitle="No single-source assets" emptyBody="Every asset is backed by at least two integrations, or no inventory has been collected yet." />
    </>
  );
}
