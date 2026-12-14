/**
 * Route table. Navigation lives in src/nav.ts; this file maps paths to page components.
 * Any nav item without an entry in PAGES renders the "Not built yet" placeholder -
 * to ship a page, import it and add `"<path>": <Component />` below (plus any detail routes in EXTRA).
 */
import type { ReactNode } from "react";
import { Route, Routes } from "react-router-dom";
import { ALL_NAV_ITEMS } from "./nav";
import { AssetDetail, Correlation, Duplicates, Inventory, InventoryChanges, Unmatched } from "./pages/assets";
import {
  AssetListPage, BackupPage, EndpointProtectionPage, EntraPage, FirewallsPage, IntunePage, IosDevices, M365Page, NetworkPage, NinjaOnePage, RecordDetail, SecurityCoverage,
  SecurityOverview, StoragePage, TintriPage, TrendPage, VmwarePage, VulnerabilitiesPage, WindowsDevices,
} from "./pages/domain";
import { Exemptions } from "./pages/Exemptions";
import { DailyAssurance } from "./pages/DailyAssurance";
import { DailyChecks } from "./pages/DailyChecks";
import { IssueDetail } from "./pages/IssueDetail";
import { Issues } from "./pages/Issues";
import { Overview } from "./pages/Overview";
import { REPORTING_ADMIN_EXTRA, REPORTING_ADMIN_PAGES } from "./pages/reportingAdminRoutes";
import { NotBuiltYet, NotFound } from "./pages/Placeholder";
import { Timeline } from "./pages/Timeline";

export const PAGES: Record<string, ReactNode> = {
  ...REPORTING_ADMIN_PAGES,
  "/": <Overview />,
  "/daily-checks": <DailyChecks />,
  "/daily-assurance": <DailyAssurance />,
  "/issues": <Issues />,
  "/exemptions": <Exemptions />,
  "/timeline": <Timeline />,
  // Infrastructure / Security / Modern Workplace (record-driven domain pages)
  "/infrastructure/vmware": <VmwarePage />,
  "/infrastructure/backup": <BackupPage />,
  "/infrastructure/storage": <StoragePage />,
  "/infrastructure/tintri": <TintriPage />,
  "/infrastructure/network": <NetworkPage />,
  "/infrastructure/firewalls": <FirewallsPage />,
  "/security": <SecurityOverview />,
  "/security/trend-vision-one": <TrendPage />,
  "/security/endpoint-protection": <EndpointProtectionPage />,
  "/security/vulnerabilities": <VulnerabilitiesPage />,
  "/security/coverage": <SecurityCoverage />,
  "/workplace/intune": <IntunePage />,
  "/workplace/entra": <EntraPage />,
  "/workplace/asset-list": <AssetListPage />,
  "/workplace/microsoft-365": <M365Page />,
  "/workplace/ninjaone": <NinjaOnePage />,
  "/workplace/windows-devices": <WindowsDevices />,
  "/workplace/ios-devices": <IosDevices />,
  // Asset management
  "/assets": <Inventory />,
  "/assets/correlation": <Correlation />,
  "/assets/unmatched": <Unmatched />,
  "/assets/duplicates": <Duplicates />,
  "/assets/changes": <InventoryChanges />,
};

/** Detail / secondary routes that are not navigation items. */
export const EXTRA: { path: string; element: ReactNode }[] = [
  ...REPORTING_ADMIN_EXTRA,
  { path: "/issues/:id", element: <IssueDetail /> },
  // Deep-link targets used across the app; replace with real pages as they are built.
  { path: "/assets/:id", element: <AssetDetail /> },
  { path: "/records/:id", element: <RecordDetail /> },
];

export function AppRoutes() {
  return (
    <Routes>
      {ALL_NAV_ITEMS.map((i) => <Route key={i.id} path={i.path} element={PAGES[i.path] ?? <NotBuiltYet title={i.label} />} />)}
      {EXTRA.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
