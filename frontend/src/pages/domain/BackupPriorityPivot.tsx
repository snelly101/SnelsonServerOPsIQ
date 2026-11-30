/** Count of vCenter VMs by the "Backup Priority" custom attribute, per vCenter. */
import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Card, CardHeader, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { formatNumber } from "@/lib/utils";

type Facet = { integration_type: string; instance_id: string; instance_name: string; kind: string; total: number };
type Breakdown = { total: number; groups: { value: string | null; count: number }[] };

const NOT_SET = "\u0000not-set";
const TYPE = "vmware_vcenter";

export function BackupPriorityPivot() {
  const facets = useQuery<Facet[]>({ queryKey: ["/records/facets", TYPE], queryFn: () => api.get("/records/facets", { integration_type: TYPE }) });
  const vcenters = (facets.data ?? []).filter((f) => f.kind === "vm").sort((a, b) => a.instance_name.localeCompare(b.instance_name));
  const breakdowns = useQueries({
    queries: vcenters.map((v) => ({
      queryKey: ["/records/breakdown", "backup-priority", v.instance_id],
      queryFn: () => api.get<Breakdown>("/records/breakdown", { field: "backup_priority", integration_type: TYPE, kind: "vm", instance_id: v.instance_id, "f.is_template": "false" }),
    })),
  });
  if (facets.isLoading || breakdowns.some((b) => b.isLoading)) return <Skeleton className="h-48" />;
  const err = facets.error ?? breakdowns.find((b) => b.error)?.error;
  if (err) return <ErrorState error={err} retry={() => { facets.refetch(); breakdowns.forEach((b) => b.refetch()); }} />;
  if (!vcenters.length) return <Card><EmptyState variant="no-records" title="No vCenter virtual machines collected">This table is built from the “Backup Priority” custom attribute on vCenter VMs. It appears once a VMware vCenter integration has collected its virtual machines.</EmptyState></Card>;

  const counts = new Map<string, Map<string, number>>(); // value -> vCenter -> count
  breakdowns.forEach((b, i) => (b.data?.groups ?? []).forEach((g) => {
    const key = g.value === null || String(g.value).trim() === "" ? NOT_SET : String(g.value);
    if (!counts.has(key)) counts.set(key, new Map());
    const row = counts.get(key)!;
    row.set(vcenters[i].instance_id, (row.get(vcenters[i].instance_id) ?? 0) + g.count);
  }));
  const values = [...counts.keys()].filter((v) => v !== NOT_SET).sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" }));
  if (counts.has(NOT_SET)) values.push(NOT_SET);
  const cell = (value: string, instanceId?: string) => instanceId ? counts.get(value)?.get(instanceId) ?? 0 : [...(counts.get(value)?.values() ?? [])].reduce((a, n) => a + n, 0);
  const colTotal = (instanceId?: string) => values.reduce((a, v) => a + cell(v, instanceId), 0);
  const link = (value: string | null, instanceId?: string) => {
    const qs = new URLSearchParams({ tab: "vms", "f.is_template": "false" });
    if (value === NOT_SET) qs.set("f.backup_priority__null", "true"); else if (value !== null) qs.set("f.backup_priority", value);
    if (instanceId) qs.set("instance_id", instanceId);
    return `/infrastructure/vmware?${qs}`;
  };
  const num = (n: number, to: string, strong = false) => n
    ? <Link to={to} className={`tabular hover:underline ${strong ? "font-semibold text-fg" : "text-accent"}`}>{formatNumber(n)}</Link>
    : <span className="tabular text-fg-subtle">0</span>;
  const onlyUnset = values.length === 1 && values[0] === NOT_SET;

  return (
    <Card>
      <CardHeader title="Virtual machines by Backup Priority" description="Count of vCenter VMs (templates excluded) by the value of the “Backup Priority” custom attribute. Select a number to list those VMs." />
      {onlyUnset && <div className="mx-3 mb-2 rounded border border-warn/30 bg-warn-soft px-3 py-2 text-xs text-warn">No VM has a “Backup Priority” value yet. Custom attributes are read on each vCenter collection: if the attribute is set in vCenter, this fills in after the next virtual machine collection.</div>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-fg-muted">
              <th scope="col" className="px-3 py-2 font-medium">Backup Priority</th>
              {vcenters.map((v) => <th key={v.instance_id} scope="col" className="px-3 py-2 text-right font-medium">{v.instance_name}</th>)}
              <th scope="col" className="px-3 py-2 text-right font-medium">Total</th>
            </tr>
          </thead>
          <tbody>
            {values.map((v) => (
              <tr key={v} className="border-b border-border/60 hover:bg-muted/40">
                <th scope="row" className="px-3 py-1.5 text-left font-normal">{v === NOT_SET ? <span className="italic text-fg-muted">Not set</span> : v}</th>
                {vcenters.map((vc) => <td key={vc.instance_id} className="px-3 py-1.5 text-right">{num(cell(v, vc.instance_id), link(v, vc.instance_id))}</td>)}
                <td className="px-3 py-1.5 text-right">{num(cell(v), link(v), true)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="text-sm font-semibold">
              <th scope="row" className="px-3 py-2 text-left">Total</th>
              {vcenters.map((vc) => <td key={vc.instance_id} className="px-3 py-2 text-right">{num(colTotal(vc.instance_id), link(null, vc.instance_id), true)}</td>)}
              <td className="px-3 py-2 text-right">{num(colTotal(), link(null), true)}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      <p className="px-3 py-2 text-2xs text-fg-subtle">Source: vCenter custom attribute “Backup Priority”, as of the latest virtual machine collection. “Not set” means the attribute has no value on the VM in vCenter.</p>
    </Card>
  );
}
