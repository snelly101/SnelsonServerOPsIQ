/**
 * Central navigation + route registry (spec section 5).
 * To add a page: build the component, then set `element` for its item in src/routes.tsx.
 * `permission` hides the item for roles that cannot use it (the backend still enforces access).
 */
import {
  Activity, AppWindow, BadgeCheck, BellRing, Boxes, Building2, CalendarClock, ClipboardCheck, ClipboardList, Cloud, Combine, Copy, Database, FileBarChart, FileClock,
  Fingerprint, Flame, GitCompare, HardDrive, HeartPulse, History, Hourglass, Laptop, LayoutDashboard, LibraryBig, ListChecks, MonitorSmartphone, Network, Plug,
  Radar, ScrollText, Server, Settings, Shield, ShieldCheck, SlidersHorizontal, Smartphone, TrendingUp, TriangleAlert, Unlink, Users, Wrench, type LucideIcon,
} from "lucide-react";

export interface NavItem {
  id: string;
  label: string;
  path: string;
  icon: LucideIcon;
  permission?: string;
  keywords?: string;
}
export interface NavGroup { id: string; label: string; items: NavItem[] }

export const NAV: NavGroup[] = [
  { id: "overview", label: "Overview", items: [
    { id: "overview", label: "Operations Overview", path: "/", icon: LayoutDashboard, keywords: "dashboard home" },
    { id: "daily-checks", label: "Daily Checks", path: "/daily-checks", icon: ListChecks, keywords: "morning checklist review sign-off" },
    { id: "daily-assurance", label: "Daily Assurance", path: "/daily-assurance", icon: ShieldCheck, keywords: "data completeness reconciliation evidence" },
    { id: "issues", label: "Issues & Alerts", path: "/issues", icon: TriangleAlert, keywords: "faults tickets helpdesk" },
    { id: "exemptions", label: "Exemptions", path: "/exemptions", icon: Hourglass, keywords: "exempt exclusion excluded exception until expiry temporary" },
    { id: "timeline", label: "Activity Timeline", path: "/timeline", icon: Activity },
  ] },
  { id: "infrastructure", label: "Infrastructure", items: [
    { id: "vmware", label: "VMware", path: "/infrastructure/vmware", icon: Server, keywords: "vcenter esxi vm vsan" },
    { id: "backup", label: "Backup & Replication", path: "/infrastructure/backup", icon: Database, keywords: "veeam" },
    { id: "storage", label: "Storage", path: "/infrastructure/storage", icon: HardDrive, keywords: "datastore vsan" },
    { id: "tintri", label: "Tintri Storage", path: "/infrastructure/tintri", icon: HardDrive, keywords: "tintri vmstore global center tgc" },
    { id: "network", label: "Network Infrastructure", path: "/infrastructure/network", icon: Network },
    { id: "firewalls", label: "Firewalls", path: "/infrastructure/firewalls", icon: Flame, keywords: "watchguard fortinet fortigate" },
  ] },
  { id: "security", label: "Security", items: [
    { id: "security-overview", label: "Security Overview", path: "/security", icon: Shield },
    { id: "trend", label: "Trend Vision One", path: "/security/trend-vision-one", icon: Radar },
    { id: "endpoint-protection", label: "Endpoint Protection", path: "/security/endpoint-protection", icon: BadgeCheck },
    { id: "vulnerabilities", label: "Vulnerabilities", path: "/security/vulnerabilities", icon: Fingerprint },
    { id: "security-coverage", label: "Security Coverage", path: "/security/coverage", icon: GitCompare },
  ] },
  { id: "workplace", label: "Modern Workplace", items: [
    { id: "intune", label: "Microsoft Intune", path: "/workplace/intune", icon: MonitorSmartphone },
    { id: "entra", label: "Microsoft Entra ID", path: "/workplace/entra", icon: Building2 },
    { id: "asset-list", label: "Asset List", path: "/workplace/asset-list", icon: ClipboardList, keywords: "assets register spreadsheet upload entra intune in store in transit stock" },
    { id: "m365", label: "Microsoft 365", path: "/workplace/microsoft-365", icon: Cloud },
    { id: "ninjaone", label: "NinjaOne", path: "/workplace/ninjaone", icon: AppWindow },
    { id: "windows", label: "Windows Devices", path: "/workplace/windows-devices", icon: Laptop },
    { id: "ios", label: "iOS Devices", path: "/workplace/ios-devices", icon: Smartphone },
  ] },
  { id: "assets", label: "Asset Management", items: [
    { id: "inventory", label: "Unified Inventory", path: "/assets", icon: Boxes, keywords: "assets devices serial hostname" },
    { id: "correlation", label: "Asset Correlation", path: "/assets/correlation", icon: Combine },
    { id: "unmatched", label: "Unmatched Assets", path: "/assets/unmatched", icon: Unlink },
    { id: "duplicates", label: "Duplicate Assets", path: "/assets/duplicates", icon: Copy },
    { id: "inventory-changes", label: "Inventory Changes", path: "/assets/changes", icon: History },
  ] },
  { id: "reporting", label: "Reporting", items: [
    { id: "daily-reports", label: "Daily Reports", path: "/reports/daily", icon: FileBarChart },
    { id: "historical-reports", label: "Historical Reports", path: "/reports/history", icon: FileClock },
    { id: "trends", label: "Operational Trends", path: "/reports/trends", icon: TrendingUp },
    { id: "audit", label: "Audit History", path: "/reports/audit", icon: ScrollText, permission: "audit.read" },
  ] },
  { id: "admin", label: "Administration", items: [
    { id: "integrations", label: "Integrations", path: "/admin/integrations", icon: Plug },
    { id: "checks", label: "Check Library", path: "/admin/checks", icon: LibraryBig },
    { id: "policies", label: "Thresholds & Policies", path: "/admin/policies", icon: SlidersHorizontal, permission: "policies.write" },
    { id: "matching-rules", label: "Asset Matching Rules", path: "/admin/matching-rules", icon: Combine, permission: "correlation.rules" },
    { id: "notification-rules", label: "Notification Rules", path: "/admin/notifications", icon: BellRing, permission: "notifications.write" },
    { id: "maintenance", label: "Maintenance Windows", path: "/admin/maintenance", icon: Wrench },
    { id: "users", label: "Users & Roles", path: "/admin/users", icon: Users, permission: "users.write" },
    { id: "retention", label: "Data Retention", path: "/admin/retention", icon: CalendarClock, permission: "retention.write" },
    { id: "app-health", label: "Application Health", path: "/admin/health", icon: HeartPulse },
    { id: "settings", label: "System Settings", path: "/admin/settings", icon: Settings, permission: "settings.write" },
  ] },
];

export const ALL_NAV_ITEMS: NavItem[] = NAV.flatMap((g) => g.items);
export const QUICK_ICON = ClipboardCheck;

export function visibleNav(can: (p: string) => boolean): NavGroup[] {
  return NAV.map((g) => ({ ...g, items: g.items.filter((i) => !i.permission || can(i.permission)) })).filter((g) => g.items.length);
}
