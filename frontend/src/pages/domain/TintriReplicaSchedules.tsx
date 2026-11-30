/** Which VMs replicate on which schedule, grouped by the schedule their newest replica came from. */
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Badge, Card, CardHeader, RelativeTime, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import type { Paged } from "@/lib/types";
import { formatNumber } from "@/lib/utils";
import type { Rec } from "./shared";

const NONE = "Schedule not reported";

function Group({ schedule, vms, defaultOpen }: { schedule: string; vms: Rec[]; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const lagging = vms.filter((v) => v.attributes.replication_lagging === true).length;
  return (
    <div className="border-t border-border first:border-t-0">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm hover:bg-muted/40">
        {open ? <ChevronDown className="size-3.5 text-fg-subtle" aria-hidden /> : <ChevronRight className="size-3.5 text-fg-subtle" aria-hidden />}
        <span className={schedule === NONE ? "italic text-fg-muted" : "font-medium"}>{schedule}</span>
        <Badge className="tabular">{formatNumber(vms.length)} {vms.length === 1 ? "VM" : "VMs"}</Badge>
        {lagging > 0 && <Badge className="tabular bg-warn-soft text-warn">{lagging} lagging</Badge>}
      </button>
      {open && (
        <div className="overflow-x-auto pb-2">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-xs text-fg-muted">
                <th scope="col" className="py-1.5 pl-9 pr-3 font-medium">Server</th>
                <th scope="col" className="px-3 py-1.5 font-medium">On VMstore</th>
                <th scope="col" className="px-3 py-1.5 font-medium">Replicates to</th>
                <th scope="col" className="px-3 py-1.5 font-medium">Replica kept for</th>
                <th scope="col" className="px-3 py-1.5 font-medium">Last replicated</th>
                <th scope="col" className="px-3 py-1.5 font-medium">State</th>
              </tr>
            </thead>
            <tbody>
              {vms.map((v) => {
                const a = v.attributes;
                return (
                  <tr key={v.id} className="border-b border-border/60 last:border-b-0 hover:bg-muted/40">
                    <td className="py-1.5 pl-9 pr-3"><Link to={`/records/${v.id}`} className="font-medium hover:underline">{v.name}</Link></td>
                    <td className="px-3 py-1.5 text-fg-muted">{String(a.vmstore_name ?? "—")}</td>
                    <td className="px-3 py-1.5">{String(a.replication_targets ?? "—")}</td>
                    <td className="px-3 py-1.5 tabular">{String(a.replica_retention ?? "—")}</td>
                    <td className="px-3 py-1.5">{a.latest_replicated_snapshot_at ? <RelativeTime value={String(a.latest_replicated_snapshot_at)} /> : "—"}</td>
                    <td className="px-3 py-1.5">
                      {a.replication_lagging === true ? <Badge className="bg-warn-soft text-warn">Lagging</Badge> : a.replication_paused === true ? <Badge tone="outline">Paused</Badge> : <span className="text-fg-muted">{String(a.replication_state ?? "—").replace(/_/g, " ").toLowerCase()}</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function TintriReplicaSchedules({ instanceId }: { instanceId: string }) {
  const q = useQuery<Paged<Rec>>({
    queryKey: ["/records", "tintri-replica-schedules", instanceId],
    queryFn: () => api.get("/records", { integration_type: "tintri_tgc", kind: "storage_vm", instance_id: instanceId || undefined, "f.replication_target_count__gt": "0", page_size: 500, sort: "name" }),
  });
  if (q.isLoading) return <Skeleton className="h-48" />;
  if (q.error) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  const vms = q.data?.items ?? [];
  if (!vms.length) return <Card><EmptyState variant="no-records" title="No replicating virtual machines collected">This appears once the Tintri virtual machine collection has run and at least one VM has an enabled outgoing replication.</EmptyState></Card>;

  const groups = new Map<string, Rec[]>();
  for (const v of vms) {
    const key = String(v.attributes.replica_schedule ?? "").trim() || NONE;
    groups.set(key, [...(groups.get(key) ?? []), v]);
  }
  const ordered = [...groups.entries()].sort((a, b) => (a[0] === NONE ? 1 : b[0] === NONE ? -1 : b[1].length - a[1].length || a[0].localeCompare(b[0])));
  const truncated = (q.data?.total ?? 0) > vms.length;

  return (
    <Card>
      <CardHeader title="Replicating servers by schedule" description={`${formatNumber(q.data?.total ?? vms.length)} VMs with an enabled outgoing replication, grouped by the snapshot schedule their newest replica came from.`} />
      {truncated && <div className="mx-3 mb-2 rounded border border-warn/30 bg-warn-soft px-3 py-2 text-xs text-warn">Showing the first {vms.length} of {q.data?.total} replicating VMs. Use the Virtual machines tab for the full list.</div>}
      {ordered.map(([schedule, list], i) => <Group key={schedule} schedule={schedule} vms={list} defaultOpen={i === 0 || ordered.length <= 3} />)}
      <p className="border-t border-border px-3 py-2 text-2xs text-fg-subtle">The schedule is read from the newest replica each VM actually sent, not from its schedule settings. A VM replicating to several destinations on different schedules appears in its own group naming both schedules.</p>
    </Card>
  );
}
