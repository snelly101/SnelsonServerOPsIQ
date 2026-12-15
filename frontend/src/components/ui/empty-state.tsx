import { Ban, CircleAlert, CloudOff, FileSearch, Inbox, Lock, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * Distinct, explicit empty states. "Nothing here" is never ambiguous:
 * no records exist / nothing matches the filter / collection failed / no permission /
 * the source cannot provide this / the request failed.
 */
export type EmptyVariant = "no-records" | "no-match" | "collection-failed" | "no-permission" | "unsupported" | "error";

const variants: Record<EmptyVariant, { icon: LucideIcon; title: string; body: string; tone: string }> = {
  "no-records": { icon: Inbox, title: "No records", body: "Nothing has been recorded here yet.", tone: "text-fg-subtle" },
  "no-match": { icon: FileSearch, title: "No results match the current filters", body: "Records exist, but none match. Adjust or clear the filters.", tone: "text-fg-subtle" },
  "collection-failed": { icon: CloudOff, title: "Data collection has failed", body: "S.A.M. could not retrieve this information from the source. An empty list here does not mean there is nothing to report.", tone: "text-crit" },
  "no-permission": { icon: Lock, title: "You do not have access", body: "Your role does not permit viewing this information.", tone: "text-fg-subtle" },
  unsupported: { icon: Ban, title: "Not supported by the source", body: "The connected platform, its version or licence does not expose this information.", tone: "text-unknown" },
  error: { icon: CircleAlert, title: "Something went wrong", body: "The request could not be completed.", tone: "text-crit" },
};

export function EmptyState({ variant, title, children, action, className }: { variant: EmptyVariant; title?: string; children?: ReactNode; action?: ReactNode; className?: string }) {
  const v = variants[variant];
  const Icon = v.icon;
  return (
    <div role={variant === "error" || variant === "collection-failed" ? "alert" : "status"} data-empty={variant}
      className={cn("flex flex-col items-center justify-center text-center px-6 py-10", className)}>
      <Icon className={cn("size-7 mb-2.5", v.tone)} strokeWidth={1.5} aria-hidden />
      <p className="text-sm font-medium">{title ?? v.title}</p>
      <p className="mt-1 text-xs text-fg-muted max-w-md">{children ?? v.body}</p>
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}

/** Maps a request error to the correct empty state. */
export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const status = error instanceof ApiError ? error.status : 0;
  if (status === 403) return <EmptyState variant="no-permission" />;
  return (
    <EmptyState variant="error" action={retry && <button className="text-xs font-medium text-accent hover:underline" onClick={retry}>Try again</button>}>
      {(error as Error)?.message}
    </EmptyState>
  );
}
