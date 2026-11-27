import { useQuery } from "@tanstack/react-query";
import { Merge } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Badge, Card, PageHeader, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useIntegrationNames } from "@/lib/queries";
import { titleCase } from "@/lib/utils";
import { assetTypeLabel } from "../domain/shared";
import { SourceBadges, type AssetRow } from "./AssetTable";
import { CorrelationActionDialog } from "./shared";

interface Group { anchor: string; value: string; asset_ids: string[]; assets: AssetRow[] }

export function Duplicates() {
  const { can } = useAuth();
  const names = useIntegrationNames();
  const q = useQuery<Group[]>({ queryKey: ["/assets/duplicates"], queryFn: () => api.get("/assets/duplicates") });
  const [merge, setMerge] = useState<{ source: AssetRow; target: AssetRow } | null>(null);
  return (
    <>
      <PageHeader title="Duplicate Assets"
        description="Groups of active assets that share a strong identifier (serial number, hostname, Entra device ID or VMware instance UUID). They may be the same device seen twice - or genuinely different devices, such as VM clones or two machines with the same hostname. Nothing is merged automatically." />
      {q.isLoading ? <Skeleton className="h-48" /> : q.isError ? <ErrorState error={q.error} retry={() => q.refetch()} />
        : q.data!.length === 0 ? <Card><EmptyState variant="no-records" title="No possible duplicates found">No two active assets share a serial number, hostname, Entra device ID or VMware instance UUID.</EmptyState></Card> : (
          <div className="space-y-3">
            {q.data!.length >= 500 && <p className="text-xs text-warn">Showing the first 500 groups.</p>}
            {q.data!.map((g) => (
              <Card key={g.anchor + g.value}>
                <div className="flex flex-wrap items-center gap-2 border-b px-3.5 py-2 text-sm">
                  <Badge tone="accent">Same {titleCase(g.anchor).toLowerCase()}</Badge><span className="font-mono text-xs break-all">{g.value}</span>
                  <span className="ml-auto text-xs text-fg-muted">{g.assets.length} assets</span>
                </div>
                <table className="w-full text-sm">
                  <tbody>{g.assets.map((a, idx) => (
                    <tr key={a.id} className="border-b last:border-0 [&>td]:px-3.5 [&>td]:py-1.5">
                      <td><Link className="font-medium hover:underline" to={`/assets/${a.id}`}>{a.display_name}</Link> <span className="text-xs text-fg-subtle">{a.ref}</span></td>
                      <td className="text-fg-muted">{assetTypeLabel(a.asset_type)}</td>
                      <td><SourceBadges sources={a.sources} names={names} /></td>
                      <td className="text-xs text-fg-muted">Serial {a.attributes?.serial_number ?? "—"}</td>
                      <td className="text-right">{can("assets.correlate") && g.assets.filter((_, j) => j !== idx).map((t) => (
                        <Button key={t.id} size="sm" variant="ghost" onClick={() => setMerge({ source: a, target: t })}><Merge /> Merge into {t.display_name === a.display_name ? t.ref : t.display_name}</Button>
                      ))}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </Card>
            ))}
          </div>
        )}
      <CorrelationActionDialog open={!!merge} onClose={() => setMerge(null)} title="Merge assets" confirmLabel="Merge" noteRequired
        description="Moves every source record of one asset onto the other. Use only when you are sure both are the same physical or virtual device. The merge is audited and can be reverted."
        invalidate={["/assets", "/correlation/decisions"]}
        run={({ note }) => api.post(`/assets/${merge!.source.id}/merge`, { into_asset_id: merge!.target.id, note })}>
        {merge && <p className="text-sm"><span className="font-medium">{merge.source.display_name}</span> ({merge.source.ref}) will be merged into <span className="font-medium">{merge.target.display_name}</span> ({merge.target.ref}).</p>}
      </CorrelationActionDialog>
    </>
  );
}
