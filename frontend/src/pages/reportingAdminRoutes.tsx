/** Routes for the Reporting and Administration sections (registered from src/routes.tsx). */
import type { ReactNode } from "react";
import { AppHealth } from "./admin/AppHealth";
import { CheckDetail } from "./admin/CheckDetail";
import { Checks } from "./admin/Checks";
import { IntegrationDetail } from "./admin/IntegrationDetail";
import { Integrations } from "./admin/Integrations";
import { Maintenance } from "./admin/Maintenance";
import { MatchingRules } from "./admin/MatchingRules";
import { Notifications } from "./admin/Notifications";
import { Policies } from "./admin/Policies";
import { Retention } from "./admin/Retention";
import { RunDetail } from "./admin/RunDetail";
import { Settings } from "./admin/Settings";
import { Users } from "./admin/Users";
import { Audit } from "./reporting/Audit";
import { DailyReports } from "./reporting/DailyReports";
import { HistoricalReports } from "./reporting/HistoricalReports";
import { ReportDetail } from "./reporting/ReportDetail";
import { Trends } from "./reporting/Trends";

export const REPORTING_ADMIN_PAGES: Record<string, ReactNode> = {
  "/reports/daily": <DailyReports />,
  "/reports/history": <HistoricalReports />,
  "/reports/trends": <Trends />,
  "/reports/audit": <Audit />,
  "/admin/integrations": <Integrations />,
  "/admin/checks": <Checks />,
  "/admin/policies": <Policies />,
  "/admin/matching-rules": <MatchingRules />,
  "/admin/notifications": <Notifications />,
  "/admin/maintenance": <Maintenance />,
  "/admin/users": <Users />,
  "/admin/retention": <Retention />,
  "/admin/health": <AppHealth />,
  "/admin/settings": <Settings />,
};

export const REPORTING_ADMIN_EXTRA: { path: string; element: ReactNode }[] = [
  { path: "/reports/daily/:id", element: <ReportDetail /> },
  { path: "/admin/checks/:id", element: <CheckDetail /> },
  { path: "/admin/integrations/runs/:id", element: <RunDetail /> },
  { path: "/admin/integrations/:id", element: <IntegrationDetail /> },
];
