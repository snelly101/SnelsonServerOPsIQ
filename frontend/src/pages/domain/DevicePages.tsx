/** Asset-type views across all sources: Windows devices and iOS / iPadOS devices. */
import { PageHeader } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { formatNumber } from "@/lib/utils";
import { AssetTable } from "../assets/AssetTable";
import { useCoverage } from "../assets/Inventory";
import { ChecksPanel } from "./panels";

function DeviceTypePage({ id, title, description, types, sources, quick, checkTest }: {
  id: string; title: string; description: string; types: string[]; sources: string[]; quick: { id: string; label: string; filters: Record<string, string> }[]; checkTest: (key: string, type: string) => boolean;
}) {
  const cov = useCoverage();
  const c = cov.data;
  const total = c ? types.reduce((n, t) => n + (c.totals[t] ?? 0), 0) : null;
  const at = types.join(",");
  return (
    <>
      <PageHeader title={title} description={description} />
      <div className="mb-3 grid gap-2 grid-cols-2 md:grid-cols-3 xl:grid-cols-5">
        <StatTile label="Active assets" value={cov.isError ? "—" : total === null ? "…" : formatNumber(total)} />
        {sources.map((s) => {
          const n = c ? types.reduce((x, t) => x + (c.matrix[t]?.[s] ?? 0), 0) : null;
          return <StatTile key={s} label={`In ${c?.integration_names[s] ?? s}`} value={cov.isError ? "—" : n === null ? "…" : formatNumber(n)} to={`?has=${s}`}
            sub={n !== null && total !== null && total - n > 0 ? `${formatNumber(total - n)} not present - use the “Missing from” filter` : undefined}
            info="Presence in the platform. Whether presence is required is decided by coverage checks and exclusions." />;
        })}
      </div>
      <AssetTable tableId={`devices-${id}`} baseParams={{ asset_type: at }} typeOptions={types} quickFilters={quick} exportName={`opsiq-${id}`}
        emptyTitle={`No ${title.toLowerCase()} in the inventory`} emptyBody="Devices appear once Intune, NinjaOne, Entra ID or Trend Vision One has collected device inventory." />
      <div className="mt-4"><ChecksPanel title="Related checks" filter={(ck) => checkTest(ck.check_key, ck.integration_type)} /></div>
    </>
  );
}

export function WindowsDevices() {
  return <DeviceTypePage id="windows" title="Windows Devices" types={["windows_laptop", "windows_desktop"]}
    description="Windows laptops and desktops across Intune, Entra ID, NinjaOne and Trend Vision One, one row per physical device. Laptops and desktops have separate thresholds from servers."
    sources={["microsoft_intune", "microsoft_entra", "ninjaone", "trend_vision_one"]}
    quick={[
      { id: "laptops", label: "Laptops", filters: { status: "active", asset_type: "windows_laptop" } }, { id: "desktops", label: "Desktops", filters: { status: "active", asset_type: "windows_desktop" } },
      { id: "no-trend", label: "In NinjaOne, missing from Trend", filters: { status: "active", has: "ninjaone", missing: "trend_vision_one" } },
      { id: "no-ninja", label: "In Intune, missing from NinjaOne", filters: { status: "active", has: "microsoft_intune", missing: "ninjaone" } },
      { id: "no-intune", label: "Not in Intune", filters: { status: "active", missing: "microsoft_intune" } },
    ]}
    checkTest={(k, t) => (t === "microsoft_intune" && /windows|complian|encrypt|sync|managed_device/.test(k) && !/ios|apple/.test(k)) || (t === "ninjaone" && /workstation|patch|reboot/.test(k)) || k === "coverage.intune_windows_rmm" || k === "coverage.ninjaone_endpoint_protection"} />;
}

export function IosDevices() {
  return <DeviceTypePage id="ios" title="iOS Devices" types={["iphone", "ipad"]}
    description="iPhones and iPads managed through Intune and registered in Entra ID. Apple push, automated-enrolment and VPP token expiry is on the Microsoft Intune page."
    sources={["microsoft_intune", "microsoft_entra"]}
    quick={[{ id: "iphone", label: "iPhones", filters: { status: "active", asset_type: "iphone" } }, { id: "ipad", label: "iPads", filters: { status: "active", asset_type: "ipad" } },
      { id: "no-intune", label: "In Entra, not in Intune", filters: { status: "active", has: "microsoft_entra", missing: "microsoft_intune" } }]}
    checkTest={(k, t) => t === "microsoft_intune" && /ios|apple|apns|dep|vpp|complian|sync/.test(k) && !/windows/.test(k)} />;
}
