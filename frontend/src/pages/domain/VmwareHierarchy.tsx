/** vCenter -> datacentre -> cluster -> host -> VMs drill-down built from collected attributes. */
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Badge, Card, CardHeader, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import type { Paged } from "@/lib/types";
import { formatNumber } from "@/lib/utils";
import { renderValue, type Rec } from "./shared";

const UNASSIGNED = "__none__";

function Node({ label, meta, children, defaultOpen = false, depth = 0 }: { label: React.ReactNode; meta?: React.ReactNode; children?: React.ReactNode; defaultOpen?: boolean; depth?: number }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div>
      <div className="flex items-center gap-2 border-b border-border/60 py-1.5 pr-3 text-sm" style={{ paddingLeft: 12 + depth * 20 }}>
        {children ? (
          <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} aria-label={open ? "Collapse" : "Expand"} className="rounded p-0.5 text-fg-subtle hover:bg-muted hover:text-fg">
            {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
          </button>
        ) : <span className="w-[18px]" />}
        <span className="min-w-0 truncate">{label}</span>
        <span className="ml-auto flex shrink-0 items-center gap-3 text-xs text-fg-muted">{meta}</span>
      </div>
      {open && children}
    </div>
  );
}

export function VmwareHierarchy({ instanceId }: { instanceId: string }) {
  const base = { integration_type: "vmware_vcenter", instance_id: instanceId || undefined, page_size: 500 };
  const clusters = useQuery<Paged<Rec>>({ queryKey: ["/records", "hier-clusters", instanceId], queryFn: () => api.get("/records", { ...base, kind: "cluster" }) });
  const hosts = useQuery<Paged<Rec>>({ queryKey: ["/records", "hier-hosts", instanceId], queryFn: () => api.get("/records", { ...base, kind: "esxi_host" }) });
  const vms = useQuery<{ total: number; groups: { value: string | null; count: number }[] }>({
    queryKey: ["/records/breakdown", "hier-vms", instanceId],
    queryFn: () => api.get("/records/breakdown", { field: "host_moref", integration_type: "vmware_vcenter", kind: "vm", instance_id: instanceId || undefined }),
  });
  if (clusters.isLoading || hosts.isLoading) return <Skeleton className="h-48" />;
  const err = clusters.error ?? hosts.error;
  if (err) return <ErrorState error={err} retry={() => { clusters.refetch(); hosts.refetch(); }} />;
  const cl = clusters.data?.items ?? [];
  const hs = hosts.data?.items ?? [];
  if (!cl.length && !hs.length) return <Card><EmptyState variant="no-records" title="No clusters or hosts collected">The hierarchy appears once host and cluster inventory has been collected from vCenter.</EmptyState></Card>;
  const vmCount = new Map((vms.data?.groups ?? []).map((g) => [g.value ?? UNASSIGNED, g.count]));
  const truncated = (clusters.data?.total ?? 0) > cl.length || (hosts.data?.total ?? 0) > hs.length || (vms.data?.groups.length ?? 0) >= 50;
  const instances = Array.from(new Map([...cl, ...hs].map((r) => [r.instance_id, r.instance_name])).entries());

  const hostNode = (h: Rec, depth: number) => {
    const n = vmCount.get(h.source_id);
    return (
      <Node key={h.id} depth={depth} label={<Link to={`/records/${h.id}`} className="hover:underline">{h.name}</Link>}
        meta={<>
          {renderValue(h.attributes.connection_state, "enum")}
          {h.attributes.in_maintenance_mode === true && <Badge tone="outline">Maintenance mode</Badge>}
          <Link className="text-accent hover:underline tabular" to={`/infrastructure/vmware?tab=vms&instance_id=${h.instance_id}&f.host_moref=${encodeURIComponent(h.source_id)}`}>
            {n === undefined ? (vms.isLoading ? "…" : "0") : formatNumber(n)} VMs
          </Link>
        </>} />
    );
  };

  return (
    <Card>
      <CardHeader title="Virtual infrastructure hierarchy" description="vCenter → datacentre → cluster → host. Select a host or its VM count to drill down." />
      {truncated && <p className="border-b px-3.5 py-1.5 text-xs text-warn">The hierarchy shows the first 500 clusters / hosts and VM counts for at most 50 hosts; use the tabs for the complete lists.</p>}
      {instances.map(([iid, iname]) => {
        const icl = cl.filter((c) => c.instance_id === iid);
        const ihs = hs.filter((h) => h.instance_id === iid);
        const dcs = Array.from(new Set(icl.map((c) => c.attributes.datacenter_name ?? "Datacentre not reported")));
        const standalone = ihs.filter((h) => !icl.some((c) => c.source_id === h.attributes.cluster_moref));
        return (
          <Node key={iid} defaultOpen label={<span className="font-semibold">{iname}</span>} meta={<>{icl.length} clusters · {ihs.length} hosts</>}>
            {dcs.map((dc) => (
              <Node key={dc} depth={1} defaultOpen label={<span className="font-medium">{dc}</span>} meta={<>{icl.filter((c) => (c.attributes.datacenter_name ?? "Datacentre not reported") === dc).length} clusters</>}>
                {icl.filter((c) => (c.attributes.datacenter_name ?? "Datacentre not reported") === dc).map((c) => {
                  const ch = ihs.filter((h) => h.attributes.cluster_moref === c.source_id);
                  return (
                    <Node key={c.id} depth={2} defaultOpen={icl.length <= 6} label={<Link to={`/records/${c.id}`} className="hover:underline">{c.name}</Link>}
                      meta={<>{renderValue(c.attributes.overall_status, "enum")}<span>HA {c.attributes.ha_enabled === true ? "on" : c.attributes.ha_enabled === false ? "off" : "—"}</span>
                        <Link className="text-accent hover:underline" to={`/infrastructure/vmware?tab=hosts&instance_id=${iid}&f.cluster_moref=${encodeURIComponent(c.source_id)}`}>{ch.length} hosts</Link></>}>
                      {ch.length ? ch.map((h) => hostNode(h, 3)) : <div className="border-b border-border/60 py-1.5 text-xs text-fg-subtle" style={{ paddingLeft: 12 + 3 * 20 + 26 }}>No hosts are reported as members of this cluster.</div>}
                    </Node>
                  );
                })}
              </Node>
            ))}
            {standalone.length > 0 && (
              <Node depth={1} defaultOpen={!icl.length} label={<span className="font-medium">Hosts not in a collected cluster</span>} meta={<>{standalone.length} hosts</>}>
                {standalone.map((h) => hostNode(h, 2))}
              </Node>
            )}
          </Node>
        );
      })}
    </Card>
  );
}
