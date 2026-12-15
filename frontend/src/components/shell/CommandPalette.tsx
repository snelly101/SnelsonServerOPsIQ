import * as D from "@radix-ui/react-dialog";
import { useQuery } from "@tanstack/react-query";
import { Boxes, CornerDownLeft, FileText, LibraryBig, Plug, Search, TriangleAlert, type LucideIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { visibleNav } from "@/nav";

interface Hit { key: string; title: string; subtitle?: string; link: string | null; icon: LucideIcon; group: string }
const GROUPS: Record<string, { label: string; icon: LucideIcon }> = {
  assets: { label: "Assets", icon: Boxes }, issues: { label: "Issues", icon: TriangleAlert }, records: { label: "Source records", icon: FileText },
  checks: { label: "Checks", icon: LibraryBig }, integrations: { label: "Integrations", icon: Plug },
};

/** Ctrl/Cmd+K global search: navigation plus server-side search across assets, issues, records, checks and integrations. */
export function CommandPalette({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const { can } = useAuth();
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [term, setTerm] = useState("");
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const t = setTimeout(() => setTerm(text.trim()), 200);
    return () => clearTimeout(t);
  }, [text]);
  useEffect(() => {
    if (!open) setText("");
  }, [open]);

  const search = useQuery<Record<string, any[]>>({ queryKey: ["/search", term], queryFn: () => api.get("/search", { q: term }), enabled: open && term.length >= 2, staleTime: 15_000 });

  const hits = useMemo<Hit[]>(() => {
    const t = text.trim().toLowerCase();
    const nav: Hit[] = visibleNav(can).flatMap((g) => g.items.map((i) => ({ key: `nav:${i.id}`, title: i.label, subtitle: g.label, link: i.path, icon: i.icon, group: "Go to", kw: `${i.label} ${g.label} ${i.keywords ?? ""}`.toLowerCase() })))
      .filter((i: any) => !t || i.kw.includes(t)).slice(0, t ? 8 : 6);
    const remote: Hit[] = Object.entries(search.data ?? {}).flatMap(([g, rows]) =>
      (rows ?? []).map((r: any) => ({ key: `${g}:${r.id}`, title: r.title, subtitle: r.subtitle, link: r.link, icon: GROUPS[g]?.icon ?? FileText, group: GROUPS[g]?.label ?? g })));
    return [...remote, ...nav];
  }, [text, search.data, can]);

  useEffect(() => setActive(0), [hits.length, term]);
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-idx="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const go = (h?: Hit) => {
    if (!h?.link) return;
    onOpenChange(false);
    navigate(h.link);
  };

  let lastGroup = "";
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-40 bg-black/45 animate-fade-in" />
        <D.Content aria-describedby={undefined} className="fixed z-50 left-1/2 top-[14vh] -translate-x-1/2 w-[calc(100vw-2rem)] max-w-xl rounded-lg border border-border bg-raised shadow-pop animate-fade-in overflow-hidden">
          <D.Title className="sr-only">Search S.A.M.</D.Title>
          <div className="flex items-center gap-2 px-3 border-b">
            <Search className="size-4 text-fg-subtle" aria-hidden />
            <input autoFocus value={text} onChange={(e) => setText(e.target.value)} placeholder="Search hostnames, serial numbers, issues, checks, pages…"
              role="combobox" aria-expanded aria-controls="cmdk-list" aria-activedescendant={hits[active] ? `cmdk-${active}` : undefined} aria-label="Global search"
              className="h-11 flex-1 bg-transparent text-sm outline-none placeholder:text-fg-subtle"
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => Math.min(hits.length - 1, a + 1)); }
                else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(0, a - 1)); }
                else if (e.key === "Enter") { e.preventDefault(); go(hits[active]); }
              }} />
            <kbd className="rounded border border-border px-1.5 text-2xs text-fg-subtle">Esc</kbd>
          </div>
          <div ref={listRef} id="cmdk-list" role="listbox" aria-label="Results" className="max-h-[50vh] overflow-y-auto p-1.5">
            {search.isFetching && term.length >= 2 && <p className="px-2 py-1 text-xs text-fg-subtle">Searching…</p>}
            {search.isError && <p role="alert" className="px-2 py-1 text-xs text-crit">Search failed: {(search.error as Error).message}</p>}
            {hits.length === 0 && !search.isFetching && <p className="px-2 py-6 text-center text-sm text-fg-muted">No matches for “{text}”.</p>}
            {hits.map((h, i) => {
              const header = h.group !== lastGroup ? h.group : null;
              lastGroup = h.group;
              const Icon = h.icon;
              return (
                <div key={h.key}>
                  {header && <div className="px-2 pt-2 pb-1 label">{header}</div>}
                  <div id={`cmdk-${i}`} data-idx={i} role="option" aria-selected={i === active} onMouseEnter={() => setActive(i)} onClick={() => go(h)}
                    className={cn("flex items-center gap-2.5 rounded px-2 py-1.5 cursor-pointer", i === active && "bg-muted")}>
                    <Icon className="size-4 text-fg-subtle shrink-0" aria-hidden />
                    <span className="truncate text-sm">{h.title}</span>
                    {h.subtitle && <span className="truncate text-xs text-fg-subtle">{h.subtitle}</span>}
                    {i === active && <CornerDownLeft className="ml-auto size-3.5 text-fg-subtle" aria-hidden />}
                  </div>
                </div>
              );
            })}
          </div>
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
