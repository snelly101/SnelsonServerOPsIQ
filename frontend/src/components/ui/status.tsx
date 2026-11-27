import {
  CircleAlert, CircleCheck, CircleDashed, CircleHelp, CircleMinus, Clock3, Info, ShieldAlert, ShieldCheck, ShieldQuestion, ShieldX, TriangleAlert, Wrench,
  type LucideIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";

/** Health is always conveyed by icon + text + colour together, never colour alone. */
type Tone = "ok" | "warn" | "crit" | "unknown" | "stale" | "info";
const toneClass: Record<Tone, string> = {
  ok: "text-ok bg-ok-soft", warn: "text-warn bg-warn-soft", crit: "text-crit bg-crit-soft",
  unknown: "text-unknown bg-unknown-soft", stale: "text-stale bg-stale-soft", info: "text-info bg-info-soft",
};
export const toneText: Record<Tone, string> = { ok: "text-ok", warn: "text-warn", crit: "text-crit", unknown: "text-unknown", stale: "text-stale", info: "text-info" };
export const toneVar: Record<Tone, string> = { ok: "--ok", warn: "--warn", crit: "--crit", unknown: "--unknown", stale: "--stale", info: "--info" };

interface Def { label: string; tone: Tone; icon: LucideIcon }

export const CHECK_STATES: Record<string, Def> = {
  healthy: { label: "Healthy", tone: "ok", icon: CircleCheck },
  warning: { label: "Warning", tone: "warn", icon: TriangleAlert },
  critical: { label: "Critical", tone: "crit", icon: CircleAlert },
  unknown: { label: "Unknown", tone: "unknown", icon: CircleHelp },
  stale: { label: "Stale", tone: "stale", icon: Clock3 },
  not_applicable: { label: "Not applicable", tone: "unknown", icon: CircleMinus },
  not_configured: { label: "Not configured", tone: "unknown", icon: CircleDashed },
};
export const ASSURANCE: Record<string, Def> = {
  verified: { label: "Verified", tone: "ok", icon: ShieldCheck },
  verified_with_exceptions: { label: "Verified with exceptions", tone: "warn", icon: ShieldAlert },
  partial: { label: "Partial", tone: "warn", icon: ShieldAlert },
  failed: { label: "Failed", tone: "crit", icon: ShieldX },
  stale: { label: "Stale", tone: "stale", icon: Clock3 },
  not_collected: { label: "Not yet collected", tone: "unknown", icon: CircleDashed },
  unverifiable: { label: "Independent verification unavailable", tone: "info", icon: ShieldQuestion },
};
export const SEVERITY: Record<string, Def> = {
  critical: { label: "Critical", tone: "crit", icon: CircleAlert },
  warning: { label: "Warning", tone: "warn", icon: TriangleAlert },
  info: { label: "Info", tone: "info", icon: Info },
};
export const WORKFLOW_LABELS: Record<string, string> = {
  new: "New", acknowledged: "Acknowledged", assigned: "Assigned", investigating: "Under investigation",
  accepted_risk: "Accepted risk", suppressed: "Temporarily suppressed",
};
export const CLASSIFICATION_LABELS: Record<string, string> = {
  ...WORKFLOW_LABELS, existing: "Existing", recurring: "Recurring", resolved: "Resolved", unknown: "Unknown – source data unavailable",
};

function Pill({ def, raw, compact, className, kind }: { def?: Def; raw: string; compact?: boolean; className?: string; kind: string }) {
  const d = def ?? { label: raw, tone: "unknown" as Tone, icon: CircleHelp };
  const Icon = d.icon;
  return (
    <span data-status={raw} title={compact ? `${kind}: ${d.label}` : undefined}
      className={cn("inline-flex items-center gap-1 rounded px-1.5 py-px text-xs font-medium whitespace-nowrap", toneClass[d.tone], className)}>
      <Icon className="size-3.5 shrink-0" aria-hidden />
      <span className={compact ? "sr-only" : undefined}><span className="sr-only">{kind}: </span>{d.label}</span>
    </span>
  );
}

export function StatusBadge({ state, compact, className }: { state: string; compact?: boolean; className?: string }) {
  return <Pill def={CHECK_STATES[state]} raw={state} compact={compact} className={className} kind="Health" />;
}
export function AssuranceBadge({ status, compact, className, short }: { status: string; compact?: boolean; className?: string; short?: boolean }) {
  const def = ASSURANCE[status];
  return <Pill def={short && status === "unverifiable" && def ? { ...def, label: "Unverifiable" } : def} raw={status} compact={compact} className={className} kind="Data assurance" />;
}
export function SeverityBadge({ severity, compact, className }: { severity: string; compact?: boolean; className?: string }) {
  return <Pill def={SEVERITY[severity]} raw={severity} compact={compact} className={className} kind="Severity" />;
}
export function MaintenanceBadge() {
  return (
    <span className="inline-flex items-center gap-1 rounded border border-border px-1.5 py-px text-2xs font-medium text-fg-muted" title="A maintenance window is active. Notifications may be suppressed; the technical result is unchanged.">
      <Wrench className="size-3" aria-hidden /> Maintenance
    </span>
  );
}

/** Small count + icon used in dense tables: renders nothing-coloured when zero. */
export function StateCount({ state, count }: { state: string; count: number }) {
  const d = CHECK_STATES[state] ?? SEVERITY[state];
  const Icon = d?.icon ?? CircleHelp;
  return (
    <span className={cn("inline-flex items-center gap-1 tabular text-xs", count ? toneText[d?.tone ?? "unknown"] : "text-fg-subtle")} title={`${d?.label ?? state}: ${count}`}>
      <Icon className="size-3.5" aria-hidden />
      <span className="sr-only">{d?.label ?? state}: </span>
      {count}
    </span>
  );
}
