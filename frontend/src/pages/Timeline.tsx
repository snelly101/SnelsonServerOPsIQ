import { useQuery } from "@tanstack/react-query";
import { Boxes, CloudOff, TriangleAlert, type LucideIcon } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/empty-state";
import { Card, PageHeader, Skeleton } from "@/components/ui/misc";
import { SeverityBadge } from "@/components/ui/status";
import { api } from "@/lib/api";
import { cn, formatDateTime, relativeTime, titleCase } from "@/lib/utils";

interface Item { at: string; kind: string; action: string; actor: string; title: string; ref?: string; severity?: string; link: string | null; detail: Record<string, any> }
const KINDS: { id: string; label: string; icon: LucideIcon }[] = [
  { id: "issue", label: "Issue activity", icon: TriangleAlert }, { id: "collection", label: "Collection problems", icon: CloudOff }, { id: "inventory", label: "Inventory changes", icon: Boxes },
];
const VERB: Record<string, string> = { created: "discovered in", missing: "no longer returned by", returned: "returned to", failed: "collection failed", partial: "collection incomplete", abandoned: "collection abandoned (worker stopped)" };

export function Timeline() {
  const [sp, setSp] = useSearchParams();
  const kind = sp.get("kind") ?? "";
  const page = Math.max(1, Number(sp.get("page") ?? 1) || 1);
  const q = useQuery<{ items: Item[]; has_more: boolean }>({ queryKey: ["/timeline", kind, page], queryFn: () => api.get("/timeline", { kind: kind || undefined, page, page_size: 50 }), refetchInterval: page === 1 ? 60_000 : false });
  const go = (patch: Record<string, string>) => {
    const n = new URLSearchParams(sp);
    for (const [k, v] of Object.entries(patch)) if (v) n.set(k, v); else n.delete(k);
    setSp(n, { replace: true });
  };
  let lastDay = "";
  return (
    <>
      <PageHeader title="Activity Timeline" description="Issue activity, collection problems and inventory changes in one chronological feed." />
      <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Filter by type">
        {[{ id: "", label: "Everything" }, ...KINDS].map((k) => (
          <button key={k.id} type="button" aria-pressed={kind === k.id} onClick={() => go({ kind: k.id, page: "" })}
            className={cn("rounded-full border px-2.5 py-0.5 text-xs font-medium", kind === k.id ? "border-accent bg-accent-soft text-accent" : "border-border text-fg-muted hover:bg-muted")}>{k.label}</button>
        ))}
      </div>
      <Card>
        {q.isLoading ? <div className="p-3.5 space-y-2.5">{Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-9" />)}</div>
          : q.isError ? <ErrorState error={q.error} retry={() => q.refetch()} />
          : q.data!.items.length === 0 ? <EmptyState variant={kind || page > 1 ? "no-match" : "no-records"} title={kind || page > 1 ? undefined : "No activity recorded yet"}>{kind || page > 1 ? undefined : "Activity appears here once integrations are collecting."}</EmptyState>
          : (
            <ol>
              {q.data!.items.map((it, idx) => {
                const day = it.at.slice(0, 10);
                const header = day !== lastDay ? day : null;
                lastDay = day;
                const Icon = KINDS.find((k) => k.id === it.kind)?.icon ?? TriangleAlert;
                const note = it.detail?.note ?? it.detail?.reason ?? it.detail?.error ?? (it.detail?.number ? `ticket ${it.detail.number}` : "");
                return (
                  <li key={idx}>
                    {header && <div className="sticky top-0 z-10 border-b bg-muted/80 backdrop-blur px-3.5 py-1 label">{new Intl.DateTimeFormat("en-GB", { dateStyle: "full" }).format(new Date(header))}</div>}
                    <div className="flex items-start gap-3 border-b px-3.5 py-2 hover:bg-muted/40">
                      <Icon className={cn("size-4 mt-0.5 shrink-0", it.kind === "collection" ? "text-crit" : "text-fg-subtle")} aria-hidden />
                      <div className="min-w-0 flex-1 text-sm">
                        {it.kind === "inventory" ? (
                          <><span className="font-medium">{it.link ? <Link to={it.link} className="hover:underline">{it.title}</Link> : it.title}</span> <span className="text-fg-muted">{VERB[it.action] ?? it.action} {it.actor}</span></>
                        ) : it.kind === "collection" ? (
                          <><span className="font-medium">{it.link ? <Link to={it.link} className="hover:underline">{it.title}</Link> : it.title}</span> <span className="text-fg-muted">— {VERB[it.action] ?? it.action}</span></>
                        ) : (
                          <><span className="text-fg-muted">{it.actor}</span> <span>{titleCase(it.action.replace("workflow:", "set workflow: ")).toLowerCase()}</span>{" "}
                            <span className="font-medium">{it.link ? <Link to={it.link} className="hover:underline">{it.ref} {it.title}</Link> : it.title}</span></>
                        )}
                        {note && <div className="text-xs text-fg-muted break-words line-clamp-2">{String(note)}</div>}
                      </div>
                      {it.kind === "issue" && it.severity && <SeverityBadge severity={it.severity} compact />}
                      <time dateTime={it.at} title={formatDateTime(it.at)} className="text-xs text-fg-subtle whitespace-nowrap">{relativeTime(it.at)}</time>
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
        <div className="flex items-center justify-end gap-2 px-3 py-2 text-xs text-fg-muted">
          <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => go({ page: page > 2 ? String(page - 1) : "" })}>Newer</Button>
          <span className="tabular">Page {page}</span>
          <Button size="sm" variant="ghost" disabled={!q.data?.has_more} onClick={() => go({ page: String(page + 1) })}>Older</Button>
        </div>
      </Card>
    </>
  );
}
