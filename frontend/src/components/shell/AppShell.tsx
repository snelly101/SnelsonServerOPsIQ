import { ChevronsLeft, ChevronsRight, CircleUser, DatabaseZap, FlaskConical, KeyRound, LogOut, Menu, Monitor, Moon, Search, Sun, TriangleAlert } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { useAuth, useAuthConfig } from "@/lib/auth";
import { useSummary } from "@/lib/queries";
import { useTheme, type ThemeChoice } from "@/lib/theme";
import { cn, titleCase } from "@/lib/utils";
import { visibleNav } from "@/nav";
import { Button } from "../ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "../ui/dropdown-menu";
import { RelativeTime, Skeleton } from "../ui/misc";
import { AssuranceBadge, StatusBadge } from "../ui/status";
import { Tooltip } from "../ui/tooltip";
import { ChangePasswordDialog } from "@/pages/ChangePassword";
import { CommandPalette } from "./CommandPalette";
import { ErrorBoundary } from "./ErrorBoundary";
import { Logo } from "./Logo";

function Sidebar({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { can } = useAuth();
  return (
    <nav aria-label="Primary" className="relative flex-1 overflow-y-auto px-2 py-2 space-y-3">
      {visibleNav(can).map((g) => (
        <div key={g.id}>
          {collapsed ? <div className="mx-2 mb-1 border-t border-sidebar-border" /> : <div className="px-2 pb-1 text-2xs font-medium uppercase tracking-wider text-sidebar-muted">{g.label}</div>}
          <ul className="space-y-px">
            {g.items.map((i) => {
              const Icon = i.icon;
              const link = (
                <NavLink to={i.path} end={i.path === "/" || i.path === "/assets" || i.path === "/security"} onClick={onNavigate}
                  className={({ isActive }) => cn(
                    "flex items-center gap-2.5 rounded px-2 h-7 text-sm text-sidebar-fg/85 hover:bg-sidebar-active hover:text-white transition-colors",
                    collapsed && "justify-center px-0",
                    isActive && "bg-sidebar-active text-white font-medium shadow-[inset_2px_0_0_0_#5b9bff]",
                  )}>
                  <Icon className="size-4 shrink-0 opacity-80" aria-hidden />
                  {collapsed ? <span className="sr-only">{i.label}</span> : <span className="truncate">{i.label}</span>}
                </NavLink>
              );
              return <li key={i.id}>{collapsed ? <Tooltip content={i.label} side="right">{link}</Tooltip> : link}</li>;
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function ThemeMenu() {
  const [theme, setTheme] = useTheme();
  const opts: [ThemeChoice, string, typeof Sun][] = [["light", "Light", Sun], ["dark", "Dark", Moon], ["system", "System", Monitor]];
  const Cur = opts.find((o) => o[0] === theme)![2];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild><Button variant="ghost" size="icon" aria-label={`Theme: ${theme}`}><Cur /></Button></DropdownMenuTrigger>
      <DropdownMenuContent className="min-w-[140px]">
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        {opts.map(([v, label, Icon]) => (
          <DropdownMenuItem key={v} onSelect={() => setTheme(v)} className={cn(theme === v && "text-accent font-medium")}><Icon /> {label}</DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function StatusStrip() {
  const { data, isLoading, isError } = useSummary();
  if (isLoading) return <Skeleton className="h-5 w-72 hidden md:block" />;
  if (isError || !data) return <span role="alert" className="hidden md:inline text-xs text-crit">Operational status unavailable</span>;
  const coll = data.collection;
  return (
    <div className="hidden md:flex items-center gap-3 text-xs text-fg-muted min-w-0">
      <Link to="/daily-checks" className="flex items-center gap-1.5 hover:text-fg" title="Current operational health (worst technical check state)">
        <span className="hidden lg:inline">Health</span> <StatusBadge state={data.health.state} />
      </Link>
      <Link to="/daily-assurance" className="flex items-center gap-1.5 hover:text-fg min-w-0" title="Data collection status: whether displayed data can be trusted">
        <DatabaseZap className="size-3.5 shrink-0" aria-hidden /><span className="hidden lg:inline">Data</span> <AssuranceBadge status={data.assurance.status} short />
      </Link>
      <span className="hidden xl:flex items-center gap-1 whitespace-nowrap" title="Oldest 'last successful collection' across all enabled integrations">
        Last global collection: {coll.instances_enabled === 0 ? <span className="text-fg-subtle">no integrations</span> : <RelativeTime value={coll.last_global_success_at} empty="not yet complete" />}
      </span>
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const { me, signOut, setPref } = useAuth();
  const cfg = useAuthConfig();
  const summary = useSummary();
  const collapsed = Boolean(me.preferences?.sidebarCollapsed);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [passwordOpen, setPasswordOpen] = useState(false);
  const loc = useLocation();
  useEffect(() => setMobileOpen(false), [loc.pathname]);
  useEffect(() => {
    const fn = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", fn);
    return () => window.removeEventListener("keydown", fn);
  }, []);
  // issues nobody has acknowledged yet (acknowledged ones stay open and are still counted on the overview)
  const si: any = summary.data?.issues;
  const outstanding = si ? (si.unacknowledged ?? si.critical + si.warning) : null;
  const critical = si ? (si.unacknowledged_critical ?? si.critical) : 0;
  const isMac = typeof navigator !== "undefined" && /Mac/i.test(navigator.platform);

  return (
    <div className="relative flex h-screen overflow-hidden">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:z-[80] focus:top-2 focus:left-2 focus:bg-accent focus:text-accent-fg focus:px-3 focus:py-1.5 focus:rounded">Skip to content</a>
      {mobileOpen && <div className="fixed inset-0 z-30 bg-black/50 lg:hidden" onClick={() => setMobileOpen(false)} aria-hidden />}
      <aside className={cn(
        "fixed inset-y-0 left-0 z-40 flex flex-col bg-sidebar border-r border-sidebar-border transition-[width,transform] duration-150 lg:static lg:translate-x-0",
        collapsed ? "lg:w-[52px] w-60" : "w-60", mobileOpen ? "translate-x-0" : "-translate-x-full",
      )}>
        <div className={cn("flex items-center h-12 px-3 border-b border-sidebar-border shrink-0", collapsed && "lg:justify-center lg:px-0")}>
          <Link to="/" aria-label="SnelsonServer S.A.M. home" className="block min-w-0 max-w-full"><Logo collapsed={collapsed && !mobileOpen} /></Link>
        </div>
        <Sidebar collapsed={collapsed && !mobileOpen} onNavigate={() => setMobileOpen(false)} />
        <div className="hidden lg:flex border-t border-sidebar-border p-2">
          <button type="button" onClick={() => setPref("sidebarCollapsed", !collapsed)} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} aria-pressed={collapsed}
            className={cn("flex items-center gap-2 rounded h-7 px-2 text-xs text-sidebar-muted hover:bg-sidebar-active hover:text-white w-full", collapsed && "justify-center px-0")}>
            {collapsed ? <ChevronsRight className="size-4" /> : <><ChevronsLeft className="size-4" /> Collapse</>}
          </button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        {cfg.data && cfg.data.environment !== "production" && (
          <div role="status" className="flex items-center justify-center gap-2 bg-warn-soft text-warn text-xs font-medium py-1 px-3 border-b border-warn/20">
            <FlaskConical className="size-3.5" aria-hidden />
            {titleCase(cfg.data.environment)} environment — not production. Any infrastructure data shown may be demonstration data.
          </div>
        )}
        <header className="flex items-center gap-3 h-12 px-3 border-b bg-surface shrink-0">
          <Button variant="ghost" size="icon" className="lg:hidden" aria-label="Open navigation" onClick={() => setMobileOpen(true)}><Menu /></Button>
          <button type="button" onClick={() => setPaletteOpen(true)} aria-label="Open global search" aria-keyshortcuts="Control+K Meta+K"
            className="flex items-center gap-2 h-7 w-9 sm:w-64 rounded border border-border bg-bg px-2 text-xs text-fg-subtle hover:border-border-strong">
            <Search className="size-3.5 shrink-0" aria-hidden />
            <span className="hidden sm:inline flex-1 text-left truncate">Search assets, issues, pages…</span>
            <kbd className="hidden sm:inline rounded border border-border px-1 text-2xs">{isMac ? "⌘" : "Ctrl"} K</kbd>
          </button>
          <StatusStrip />
          <div className="ml-auto flex items-center gap-1">
            <Tooltip content={outstanding === null ? "Issues not yet acknowledged" : `${outstanding} issue${outstanding === 1 ? "" : "s"} not yet acknowledged (${critical} critical)`}>
              <Link to="/issues" aria-label={`Issues not yet acknowledged${outstanding !== null ? `: ${outstanding}` : ""}`}
                className="relative inline-flex items-center gap-1.5 h-7 rounded px-2 text-xs font-medium text-fg-muted hover:bg-muted hover:text-fg">
                <TriangleAlert className={cn("size-4", critical ? "text-crit" : outstanding ? "text-warn" : "")} aria-hidden />
                <span className="tabular">{outstanding ?? "–"}</span>
              </Link>
            </Tooltip>
            <ThemeMenu />
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button type="button" className="flex items-center gap-2 h-7 rounded px-1.5 hover:bg-muted text-sm" aria-label="User menu">
                  <CircleUser className="size-5 text-fg-subtle" aria-hidden />
                  <span className="hidden md:inline max-w-[140px] truncate">{me.display_name}</span>
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent className="w-60">
                <div className="px-2 py-1.5">
                  <div className="text-sm font-medium truncate">{me.display_name}</div>
                  <div className="text-xs text-fg-muted truncate">{me.email}</div>
                  <div className="mt-1 text-2xs text-fg-subtle">Role: <span className="font-medium text-fg-muted">{titleCase(me.role)}</span></div>
                </div>
                <DropdownMenuSeparator />
                {me.auth_source === "local" && <DropdownMenuItem onSelect={() => setPasswordOpen(true)}><KeyRound /> Change password</DropdownMenuItem>}
                <DropdownMenuItem onSelect={() => void signOut()}><LogOut /> Sign out</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </header>
        <main id="main" tabIndex={-1} className="relative flex-1 overflow-y-auto focus:outline-none">
          <div className="mx-auto max-w-[1680px] px-4 py-4 lg:px-5"><ErrorBoundary resetKey={loc.pathname}>{children}</ErrorBoundary></div>
        </main>
      </div>
      <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} />
      {passwordOpen && <ChangePasswordDialog open onOpenChange={setPasswordOpen} />}
    </div>
  );
}
