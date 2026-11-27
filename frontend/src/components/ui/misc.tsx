import { Info } from "lucide-react";
import type { HTMLAttributes, ReactNode } from "react";
import { cn, formatDateTime, relativeTime } from "@/lib/utils";
import { Tooltip } from "./tooltip";

export function Card({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("rounded-md border border-border bg-surface", className)} {...props} />;
}
export function CardHeader({ title, description, actions, info, className }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; info?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex items-start justify-between gap-3 px-3.5 py-2.5 border-b", className)}>
      <div className="min-w-0">
        <h2 className="text-sm font-semibold flex items-center gap-1.5">
          {title}
          {info && <InfoTip>{info}</InfoTip>}
        </h2>
        {description && <p className="text-xs text-fg-muted mt-0.5">{description}</p>}
      </div>
      {actions && <div className="flex items-center gap-1.5 shrink-0">{actions}</div>}
    </div>
  );
}

export function InfoTip({ children }: { children: ReactNode }) {
  return (
    <Tooltip content={children}>
      <button type="button" className="text-fg-subtle hover:text-fg rounded" aria-label="How this is calculated"><Info className="size-3.5" /></button>
    </Tooltip>
  );
}

export function Badge({ className, tone = "neutral", ...props }: HTMLAttributes<HTMLSpanElement> & { tone?: "neutral" | "accent" | "outline" }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded px-1.5 py-px text-2xs font-medium whitespace-nowrap",
        { neutral: "bg-muted text-fg-muted", accent: "bg-accent-soft text-accent", outline: "border border-border text-fg-muted" }[tone],
        className,
      )}
      {...props}
    />
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cn("animate-pulse rounded bg-muted", className)} />;
}

export function PageHeader({ title, description, actions, children }: { title: string; description?: ReactNode; actions?: ReactNode; children?: ReactNode }) {
  return (
    <header className="mb-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
          {description && <p className="mt-0.5 text-sm text-fg-muted max-w-3xl">{description}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </header>
  );
}

export function KeyValue({ items, columns = 1, className }: { items: [ReactNode, ReactNode][]; columns?: 1 | 2; className?: string }) {
  return (
    <dl className={cn("grid gap-x-6 gap-y-1.5 text-sm", columns === 2 ? "sm:grid-cols-2" : "", className)}>
      {items.map(([k, v], i) => (
        <div key={i} className="grid grid-cols-[minmax(110px,38%)_1fr] gap-2 min-w-0">
          <dt className="text-fg-muted truncate">{k}</dt>
          <dd className="min-w-0 break-words">{v === null || v === undefined || v === "" ? <span className="text-fg-subtle">—</span> : v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Relative time with the absolute timestamp on hover and in the title for assistive tech. */
export function RelativeTime({ value, className, empty = "never" }: { value?: string | null; className?: string; empty?: string }) {
  if (!value) return <span className={cn("text-fg-subtle", className)}>{empty}</span>;
  return (
    <Tooltip content={formatDateTime(value)}>
      <time dateTime={value} className={cn("whitespace-nowrap", className)} tabIndex={0}>{relativeTime(value)}</time>
    </Tooltip>
  );
}

export function JsonView({ value, className }: { value: unknown; className?: string }) {
  return (
    <pre className={cn("rounded border border-border bg-muted/50 p-2.5 text-xs font-mono leading-relaxed overflow-auto max-h-80 whitespace-pre-wrap break-words", className)}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function ErrorNote({ error, className }: { error: unknown; className?: string }) {
  if (!error) return null;
  return <p role="alert" className={cn("rounded border border-crit/30 bg-crit-soft px-2.5 py-1.5 text-xs text-crit", className)}>{(error as Error).message ?? String(error)}</p>;
}
