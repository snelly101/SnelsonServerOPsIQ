import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { cn } from "@/lib/utils";
import { InfoTip } from "./misc";

type Tone = "default" | "ok" | "warn" | "crit" | "unknown" | "stale" | "info";
const tones: Record<Tone, string> = { default: "text-fg", ok: "text-ok", warn: "text-warn", crit: "text-crit", unknown: "text-unknown", stale: "text-stale", info: "text-info" };

/** Compact metric. When `to` is given the whole tile is a deep link to the filtered records. */
export function StatTile({ label, value, sub, to, tone = "default", icon, info, className }: {
  label: string; value: ReactNode; sub?: ReactNode; to?: string; tone?: Tone; icon?: ReactNode; info?: ReactNode; className?: string;
}) {
  const body = (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-fg-muted truncate">{label}</span>
        {to ? <ChevronRight className="size-3.5 text-fg-subtle opacity-0 group-hover:opacity-100 transition-opacity" aria-hidden /> : null}
      </div>
      <div className={cn("mt-1 flex items-center gap-1.5 text-xl font-semibold tabular leading-7", tones[tone])}>
        {icon}
        {value}
      </div>
      {sub && <div className="mt-0.5 text-2xs text-fg-subtle truncate" title={typeof sub === "string" ? sub : undefined}>{sub}</div>}
    </>
  );
  const cls = cn("group relative block rounded-md border border-border bg-surface px-3 py-2.5 min-w-0", to && "hover:border-border-strong hover:bg-muted/40 transition-colors", className);
  return (
    <div className="relative min-w-0">
      {to ? <Link to={to} className={cls}>{body}</Link> : <div className={cls}>{body}</div>}
      {info && <span className="absolute right-2 bottom-2"><InfoTip>{info}</InfoTip></span>}
    </div>
  );
}
