# S.A.M. frontend

React 18 + TypeScript + Vite + Tailwind CSS, shadcn/ui-style components (Radix primitives,
hand-authored in `src/components/ui`), lucide-react icons, Recharts, TanStack Query and React Router.

The frontend only ever talks to the S.A.M. backend under `/api` (same origin, cookie session).
It never calls infrastructure or vendor APIs and contains **no mock or fabricated data** - every
figure on screen comes from the API, and every page has explicit loading / empty / error states.

## Commands

```bash
npm ci
npm run dev        # http://localhost:5173, proxies /api -> http://localhost:8000
npm run typecheck
npm test           # vitest (jsdom)
npm run build      # type-check + production bundle in dist/
```

All dependency versions are pinned exactly in `package.json` (+ `package-lock.json`).
Fonts (Inter variable) are bundled from `@fontsource-variable/inter`; nothing is loaded from a CDN.
The build emits no inline scripts, so it runs under `script-src 'self'`. React/Radix/Recharts set
element styles through the CSSOM (not blocked by CSP); if you set `style-src`, allow `'self'` and,
for Radix's positioned popovers, `'unsafe-inline'` for *style attributes only* (`style-src-attr`).

## Structure

```
src/
  nav.ts                 navigation tree (spec section 5): groups, items, paths, icons, permissions
  routes.tsx             path -> page component map (PAGES) + detail routes (EXTRA)
  App.tsx, main.tsx      auth gate, providers
  index.css              design tokens (CSS variables, light + dark), base styles
  lib/
    api.ts               fetch wrapper: CSRF header, ApiError, 401 handling, file download
    auth.tsx             useMe / AuthProvider / useAuth(): me, can(permission), setPref, signOut
    theme.tsx            light / dark / system, persisted in user preferences
    queries.ts           shared queries: useSummary, useMeta, useUsers, useIntegrationNames
    utils.ts             cn, date/number formatting, relativeTime, toQuery
    types.ts             API response types used so far
  components/
    ui/                  design system (see below)
    table/DataTable.tsx  server-side data table;  table/state.ts  URL <-> table state
    charts/TrendChart.tsx  TrendChart (line/bar, gaps stay gaps), StateBar
    issues/IssueDialogs.tsx  IssueActionDialog (single + bulk workflow actions)
    shell/               AppShell (sidebar, top bar), CommandPalette (Ctrl/Cmd+K), ErrorBoundary, Logo
  pages/                 Overview, DailyChecks, DailyAssurance, Issues, IssueDetail, Timeline, Login, Placeholder
  test/                  vitest tests
```

## Adding a page

1. Create `src/pages/MyPage.tsx`. Start with `<PageHeader title=… description=… actions=… />`.
2. Register it in `src/routes.tsx`: add `"/its/path": <MyPage />` to `PAGES` (the path must match the
   item in `src/nav.ts`). Until then the route renders the **"Not built yet"** placeholder.
   Detail routes (`/thing/:id`) go in `EXTRA` - several are already reserved there as placeholders
   (`/assets/:id`, `/records/:id`, `/reports/daily/:id`, `/admin/checks/:id`,
   `/admin/integrations/:id`, `/admin/integrations/runs/:id`) because existing pages link to them.
3. Fetch with TanStack Query and the `api` client; use the endpoint path as the first query-key element
   (`["/issues", id]`) so mutations can invalidate by prefix.
4. Gate write controls with `useAuth().can("permission")` (permissions come from `/api/auth/me`;
   the backend still enforces them).
5. Put filter state in the URL (`useSearchParams`) so every view is deep-linkable.

A list page is normally just a `DataTable`:

```tsx
<DataTable<Row>
  tableId="records-vms"              // saved views + per-user layout key
  endpoint="/records"                // must return {items,total,page,page_size}
  baseParams={{ integration_type: "vmware_vcenter", kind: "vm" }}
  rowKey={(r) => r.id}
  columns={[{ id: "name", header: "Name", sortKey: "name", pinned: true, cell: (r) => r.name },
            { id: "power", header: "Power", sortKey: "attr.power_state", cell: (r) => r.attributes.power_state }]}
  filters={[{ key: "f.power_state", label: "Power state", type: "select", options: [...] }]}
  quickFilters={[{ id: "off", label: "Powered off", filters: { "f.power_state": "poweredOff" } }]}
  defaultSort="name" searchable="Search VMs" exportName="opsiq-vms"
  onRowClick={(r) => navigate(`/records/${r.id}`)}
  emptyVariant="no-records"          // or "collection-failed" / "unsupported" when you know why it is empty
/>
```

## DataTable features

Server-side pagination and sorting (click = single sort asc → desc → none; **Shift-click** adds a
column to a multi-sort, sent as `sort=-a,b`), search box (`q`), select/text filters, exclusive
quick-filter chips, `passthrough` deep-link params shown as removable chips, column visibility,
column resizing, row selection with a bulk-action bar, expandable rows (`renderExpanded`), saved
views (`/api/views?page=<tableId>`, optionally shared), CSV export (`format=csv` with the current
filters), skeleton loading, and distinct empty states ("no records" vs "no match" vs error /
no-permission, or a caller-supplied variant). Table state lives in the query string; layout
(hidden columns, widths, page size) is stored per user under `preferences.tables[tableId]`.

Pages are capped at 500 rows by the API, so rows are not virtualised.

## Design system (`src/components/ui`)

| File | Exports |
|---|---|
| `button.tsx` | `Button` (variants primary / secondary / outline / ghost / danger; sizes sm / md / icon; `loading`) |
| `input.tsx` | `Input`, `Textarea`, `Select` (native, styled), `Field` (label + hint + error wiring) |
| `checkbox.tsx` | `Checkbox` (Radix, supports indeterminate) |
| `dialog.tsx` | `Dialog` (modal with title/description/footer), `Sheet` (right-hand side panel) |
| `dropdown-menu.tsx` | `DropdownMenu*` (items, checkbox items, label, separator) |
| `tabs.tsx` | `Tabs`, `TabsList`, `TabsTrigger`, `TabsContent` |
| `tooltip.tsx` | `Tooltip`, `TooltipProvider` |
| `toast.tsx` | `ToastProvider`, `useToast()` → `success()` / `error()` |
| `empty-state.tsx` | `EmptyState` (variants `no-records`, `no-match`, `collection-failed`, `no-permission`, `unsupported`, `error`), `ErrorState` (maps an API error to the right variant) |
| `status.tsx` | `StatusBadge` (check states), `AssuranceBadge`, `SeverityBadge`, `MaintenanceBadge`, `StateCount`; label maps `CHECK_STATES`, `ASSURANCE`, `SEVERITY`, `WORKFLOW_LABELS`, `CLASSIFICATION_LABELS` |
| `stat-tile.tsx` | `StatTile` (metric; `to` makes the whole tile a deep link) |
| `misc.tsx` | `Card`, `CardHeader`, `InfoTip`, `Badge`, `Skeleton`, `PageHeader`, `KeyValue`, `RelativeTime`, `JsonView`, `ErrorNote` |

Rules the components encode - please keep them:

* **Status is never colour alone**: badges always carry an icon and text (visually hidden in `compact` mode).
  An unrecognised state renders as *unknown*, never healthy.
* **Semantic colours are reserved** for operational state: green healthy, amber warning, red critical,
  grey unknown / unavailable, purple stale, blue informational. Use neutrals + the blue accent for everything else.
* **Infrastructure health and data assurance are always shown separately** (`StatusBadge` vs `AssuranceBadge`).
* **Empty is explained**: choose the `EmptyState` variant that says *why* nothing is shown.
* Tokens are CSS variables in `src/index.css` exposed as Tailwind colours (`bg-surface`, `text-fg-muted`,
  `border-border`, `text-crit`, `bg-warn-soft`, …). Do not hard-code colours. Charts take token names (`"--crit"`).
* Dense by default: 13 px body text, 28–32 px controls, `rounded` (5 px), borders instead of shadows.

## Authentication flow

`GET /api/auth/me` → 401 shows the sign-in page ("Sign in with Microsoft" →
`/api/auth/login?next=<current path>`). The development sign-in form appears only when
`GET /api/auth/config` reports `dev_auth_enabled`. A banner is shown whenever the backend
environment is not `production`. Any later 401 returns the user to sign-in.

## Reporting and Administration pages

`src/pages/reporting/` (Daily Reports + schedules, report detail, Historical Reports, Operational Trends,
Audit History) and `src/pages/admin/` (Integrations + collection log + capability matrix, integration
and run detail, Check Library + check editor, Thresholds & Policies, Asset Matching Rules + attribute
precedence, Notification Rules, Maintenance Windows, Users & Roles, Data Retention, Application Health,
System Settings). Their routes are registered in `src/pages/reportingAdminRoutes.tsx`.

Helpers local to these sections live in `src/pages/admin/shared.tsx`: `useAct()` (mutation + toast +
invalidate-by-endpoint), `SimpleTable` (small un-paged lists), `QueryBody` (loading/error switch),
`ConfirmDialog`, `ReadOnlyNote` (explains disabled controls for the role), `OpStatus` / `RunStatus` /
`YesNo` (icon + text status for S.A.M.'s own components), `ChipSelect`, `TagInput`, `Toggle`,
`formatBytes` / `formatMs`, and the capability status vocabulary `CAPABILITY`.
`src/pages/admin/SchemaForm.tsx` renders a form from a connector's config JSON schema (`/api/meta`).
Stored credentials are never requested or displayed - secret inputs are write-only.

