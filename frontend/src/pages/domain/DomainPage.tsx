/**
 * Generic, configuration-driven page for one operational domain. Everything shown comes from the
 * generic records / checks / issues / capability APIs, so new record kinds only need a config entry.
 */
import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { DataTable, type Column } from "@/components/table/DataTable";
import { EmptyState, ErrorState, type EmptyVariant } from "@/components/ui/empty-state";
import { Badge, PageHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { StatTile } from "@/components/ui/stat-tile";
import { SeverityBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { useIntegrationNames } from "@/lib/queries";
import type { Issue } from "@/lib/types";
import { cn, formatNumber } from "@/lib/utils";
import { CapabilityPanel, ChecksPanel, InstanceStrip, useInstances, type DailyCheckItem } from "./panels";
import { attrCols, instanceCol, nameCol, seenCol, type DomainConfig, type DomainTab, type Rec } from "./shared";

interface Facet { integration_type: string; instance_id: string; kind: string; total: number; missing: number }
interface AssuranceItem { instance_id: string; category: string; status: string; type_key: string; exceptions: { code: string; message: string }[] }

const ISSUE_COLUMNS: Column<Issue>[] = [
  { id: "severity", header: "Severity", sortKey: "severity", width: 104, cell: (r) => <SeverityBadge severity={r.severity} /> },
  { id: "ref", header: "ID", sortKey: "ref", width: 92, cell: (r) => <span className="tabular text-xs text-fg-muted">{r.ref}</span> },
  { id: "title", header: "Issue", sortKey: "title", pinned: true, minWidth: 320, cell: (r) => <Link to={`/issues/${r.id}`} className="font-medium hover:underline" onClick={(e) => e.stopPropagation()}>{r.title}</Link> },
  { id: "instance", header: "Instance", width: 170, cell: (r) => <span className="text-xs text-fg-muted">{r.instance_name ?? "—"}</span> },
  { id: "first", header: "First detected", sortKey: "first_detected_at", width: 120, cell: (r) => <RelativeTime className="text-xs" value={r.first_detected_at} /> },
  { id: "last", header: "Last detected", sortKey: "last_detected_at", width: 120, cell: (r) => <RelativeTime className="text-xs" value={r.last_detected_at} /> },
  { id: "tickets", header: "Helpdesk ticket", width: 140, cell: (r) => (r.tickets.length ? <span className="text-xs">{r.tickets.map((t) => t.number).join(", ")}</span> : <span className="text-xs text-warn">No ticket</span>) },
];

/** Open issues for a set of integration types (optionally one instance). */
export function IssuesTable({ tableId, types, instanceId, extra }: { tableId: string; types?: string[]; instanceId?: string; extra?: Record<string, string> }) {
  const navigate = useNavigate();
  return (
    <DataTable<Issue> tableId={tableId} endpoint="/issues" columns={ISSUE_COLUMNS} rowKey={(r) => r.id}
      baseParams={{ state: "active", integration_type: types?.join(","), instance_id: instanceId || undefined, ...extra }}
      defaultFilters={{ acknowledged: "false" }}
      quickFilters={[{ id: "unack", label: "Not acknowledged", filters: { acknowledged: "false" } }, { id: "acked", label: "Acknowledged", filters: { acknowledged: "true" } },
        { id: "all", label: "All open", filters: {} }]}
      searchable="Search issues" exportName={tableId} onRowClick={(r) => navigate(`/issues/${r.id}`)}
      emptyTitle="No active issues" emptyBody="No open issues are recorded for this area. Check the data assurance status above before treating this as healthy." />
  );
}

function RecordsTab({ cfg, tab, instanceId, hasInstances, assurance }: { cfg: DomainConfig; tab: DomainTab; instanceId: string; hasInstances: boolean; assurance: AssuranceItem[] }) {
  const navigate = useNavigate();
  const columns = useMemo(() => [nameCol(tab.nameHeader), ...attrCols(tab.columns), instanceCol, seenCol], [tab]);
  const tabTypes = tab.types.split(",");
  const rel = assurance.filter((a) => tabTypes.includes(a.type_key) && (!tab.category || a.category === tab.category) && (!instanceId || a.instance_id === instanceId));
  let variant: EmptyVariant = "no-records";
  let title: string | undefined;
  let body: string | undefined;
  if (!hasInstances) {
    title = "No integration configured";
    body = "No integration instance of this type has been added, so there is nothing to show. An administrator can add one under Administration → Integrations.";
  } else if (rel.length && rel.every((a) => a.exceptions?.some((e) => e.code === "capability_unsupported"))) {
    variant = "unsupported";
    body = rel[0].exceptions.find((e) => e.code === "capability_unsupported")?.message;
  } else if (rel.some((a) => a.status === "failed")) {
    variant = "collection-failed";
  } else if (rel.length === 0 || rel.every((a) => a.status === "not_collected")) {
    title = "Not yet collected";
    body = "No collection has completed for this data category yet. An empty list here does not mean there is nothing to report.";
  }
  return (
    <>
      {tab.note && <div className="mb-3 rounded border border-border bg-muted/40 px-3 py-2 text-xs text-fg-muted">{tab.note}</div>}
      <DataTable<Rec> key={tab.id} tableId={`domain-${cfg.id}-${tab.id}`} endpoint="/records" columns={columns} rowKey={(r) => r.id}
        baseParams={{ integration_type: tab.types, kind: tab.kinds, asset_type: tab.assetTypes, instance_id: instanceId || undefined, ...tab.extraBaseParams }}
        filters={[...(tab.filters ?? []), { key: "presence", label: "Presence", type: "select", options: [{ value: "present", label: "Present in source" }, { value: "missing", label: "Missing from source" }, { value: "all", label: "All" }] }]}
        quickFilters={tab.quickFilters} passthrough={tab.passthrough} defaultSort={tab.defaultSort ?? "name"}
        searchable={`Search ${tab.label.toLowerCase()}`} exportName={`opsiq-${cfg.id}-${tab.id}`}
        onRowClick={(r) => navigate(`/records/${r.id}`)} emptyVariant={variant} emptyTitle={title} emptyBody={body} />
    </>
  );
}

export function DomainPage({ config }: { config: DomainConfig }) {
  const names = useIntegrationNames();
  const [sp, setSp] = useSearchParams();
  const inst = useInstances(config.types);
  const instanceId = sp.get("instance_id") ?? "";
  const special = [...(config.extraTabs ?? []).map((t) => ({ id: t.id, label: t.label })), { id: "checks", label: "Checks" }, { id: "issues", label: "Open issues" }, { id: "capabilities", label: "Capabilities & limitations" }];
  const allTabs = [...(config.leadTabs ?? []).map((t) => ({ id: t.id, label: t.label })), ...config.tabs.map((t) => ({ id: t.id, label: t.label })), ...special];
  const tabId = allTabs.some((t) => t.id === sp.get("tab")) ? sp.get("tab")! : allTabs[0].id;
  const tab = config.tabs.find((t) => t.id === tabId);

  const go = (nextTab: string, nextInstance: string) => {
    const n = new URLSearchParams();
    if (nextTab !== allTabs[0].id) n.set("tab", nextTab);
    if (nextInstance) n.set("instance_id", nextInstance);
    setSp(n, { replace: false });
  };

  const allTypes = Array.from(new Set(config.tabs.flatMap((t) => t.types.split(","))));
  const facets = useQuery<Facet[]>({ queryKey: ["/records/facets", allTypes.join(",")], queryFn: () => api.get("/records/facets", { integration_type: allTypes.join(",") }), staleTime: 30_000 });
  const assurance = useQuery<{ items: AssuranceItem[] }>({ queryKey: ["/assurance"], queryFn: () => api.get("/assurance"), staleTime: 30_000 });
  const count = (t: DomainTab): number | null => {
    if (!facets.data) return null;
    if (t.assetTypes || t.extraBaseParams) return null; // facet counts are per kind only
    const types = t.types.split(","), kinds = t.kinds.split(",");
    return facets.data.filter((f) => types.includes(f.integration_type) && kinds.includes(f.kind) && (!instanceId || f.instance_id === instanceId)).reduce((n, f) => n + f.total - f.missing, 0);
  };

  const tiles = config.tiles ?? [];
  const tileQueries = useQueries({
    queries: tiles.map((t) => {
      const dt = config.tabs.find((x) => x.id === t.tab)!;
      const params = { field: t.field, integration_type: dt.types, kind: dt.kinds, asset_type: dt.assetTypes, instance_id: instanceId || undefined, exclude_vdi: config.tilesExcludeVdi || undefined, ...dt.extraBaseParams };
      return { queryKey: ["/records/breakdown", params], queryFn: () => api.get<{ total: number; groups: { value: string | null; count: number }[] }>("/records/breakdown", params), staleTime: 30_000 };
    }),
  });

  const shown = inst.instances.filter((i) => !instanceId || i.id === instanceId);
  const sum = (f: (i: (typeof shown)[number]) => number) => shown.reduce((n, i) => n + f(i), 0);
  const checkFilter = (c: DailyCheckItem) =>
    ((config.types.includes(c.integration_type) && (!config.checkFilter || config.checkFilter(c.check_key, c.integration_type))) || (config.extraCheckKeys ?? []).includes(c.check_key))
    && (!instanceId || c.instance_id === instanceId || (config.extraCheckKeys ?? []).includes(c.check_key));
  const typeQs = `integration_type=${config.types.join(",")}${instanceId ? `&instance_id=${instanceId}` : ""}`;

  return (
    <>
      <PageHeader title={config.title} description={config.description} />
      {config.notice && <div className="mb-3 rounded border border-info/30 bg-info-soft px-3 py-2 text-xs text-info">{config.notice}</div>}

      {inst.isLoading ? <Skeleton className="h-24" /> : inst.isError ? <ErrorState error={inst.error} retry={() => inst.refetch()} />
        : inst.instances.length === 0 ? (
          <div className="rounded-md border border-border bg-surface">
            <EmptyState variant="no-records" title={`No ${config.types.map((t) => names[t] ?? t).join(" / ")} integration is configured`}
              action={<Link to="/admin/integrations" className="text-xs font-medium text-accent hover:underline">Open Integrations</Link>}>
              Nothing is shown as healthy here because nothing is being collected. Add an integration instance to start collection.
            </EmptyState>
          </div>
        ) : <InstanceStrip instances={inst.instances} selected={instanceId} onSelect={(id) => go(tabId, id)} names={names} />}

      {inst.instances.length > 0 && (
        <div className="mt-3 grid gap-2 grid-cols-2 md:grid-cols-4 xl:grid-cols-6">
          <StatTile label="Critical issues" value={formatNumber(sum((i) => i.status?.issues?.critical ?? 0))} tone={sum((i) => i.status?.issues?.critical ?? 0) ? "crit" : "default"} to={`/issues?state=active&severity=critical&${typeQs}`} />
          <StatTile label="Warning issues" value={formatNumber(sum((i) => i.status?.issues?.warning ?? 0))} tone={sum((i) => i.status?.issues?.warning ?? 0) ? "warn" : "default"} to={`/issues?state=active&severity=warning&${typeQs}`} />
          <StatTile label="Checks not assessed" value={formatNumber(sum((i) => (i.status?.checks?.unknown ?? 0) + (i.status?.checks?.stale ?? 0)))} tone={sum((i) => (i.status?.checks?.unknown ?? 0) + (i.status?.checks?.stale ?? 0)) ? "unknown" : "default"}
            sub="unknown or stale" info="Checks that could not be evaluated on current, complete data. They are not counted as healthy." />
          {tiles.map((t, idx) => {
            const q = tileQueries[idx];
            const n = q.data ? q.data.groups.filter((g) => g.value !== null && t.values.map((v) => v.toLowerCase()).includes(String(g.value).toLowerCase())).reduce((a, g) => a + g.count, 0) : null;
            const nulls = q.data?.groups.find((g) => g.value === null)?.count ?? 0;
            const qs = new URLSearchParams({ tab: t.tab, [`f.${t.field}`]: t.values.join("|") });
            if (instanceId) qs.set("instance_id", instanceId);
            return <StatTile key={t.label} label={t.label} value={q.isError ? "—" : n === null ? "…" : formatNumber(n)} tone={n ? t.tone ?? "default" : "default"} to={`?${qs}`}
              sub={q.data ? `of ${formatNumber(q.data.total)}${nulls ? ` · ${nulls} not reported` : ""}` : undefined} info={t.info} />;
          })}
        </div>
      )}

      <div className="mt-4 flex gap-4 border-b border-border overflow-x-auto" role="tablist" aria-label={`${config.title} views`}>
        {allTabs.map((t) => {
          const dt = config.tabs.find((x) => x.id === t.id);
          const n = dt ? count(dt) : null;
          return (
            <button key={t.id} role="tab" aria-selected={t.id === tabId} onClick={() => go(t.id, instanceId)}
              className={cn("-mb-px whitespace-nowrap border-b-2 px-0.5 pb-2 pt-1 text-sm font-medium", t.id === tabId ? "border-accent text-fg" : "border-transparent text-fg-muted hover:text-fg")}>
              {t.label}{n !== null && <Badge className="ml-1.5 tabular">{formatNumber(n)}</Badge>}
            </button>
          );
        })}
      </div>
      <div className="pt-3" role="tabpanel">
        {tab ? <RecordsTab cfg={config} tab={{ ...tab, passthrough: { ...Object.fromEntries(tiles.filter((t) => t.tab === tab.id && !(tab.filters ?? []).some((f) => f.key === `f.${t.field}`)).map((t) => [`f.${t.field}`, t.label])), ...tab.passthrough } }}
          instanceId={instanceId} hasInstances={inst.instances.some((i) => tab.types.split(",").includes(i.type_key)) || !inst.data} assurance={assurance.data?.items ?? []} />
          : tabId === "checks" ? <ChecksPanel filter={checkFilter} />
          : tabId === "issues" ? <IssuesTable tableId={`domain-${config.id}-issues`} types={config.types} instanceId={instanceId} />
          : tabId === "capabilities" ? <CapabilityPanel types={config.types} filter={config.capabilityFilter} />
          : [...(config.leadTabs ?? []), ...(config.extraTabs ?? [])].find((t) => t.id === tabId)?.render({ instanceId })}
      </div>
    </>
  );
}
