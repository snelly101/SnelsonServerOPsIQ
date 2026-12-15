/**
 * Small building blocks shared by the Administration and Reporting pages.
 * (Kept here rather than in components/ui so the design-system API stays unchanged.)
 */
import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert, CircleHelp, Lock, TriangleAlert, X } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { EmptyState, ErrorState, type EmptyVariant } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/misc";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

/** Runs a mutation with toast feedback and invalidates queries by endpoint prefix. */
export function useAct() {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const run = async <T,>(fn: () => Promise<T>, ok?: string, invalidate: string[] = []): Promise<T | undefined> => {
    setBusy(true);
    try {
      const r = await fn();
      if (ok) toast.success(ok);
      await Promise.all(invalidate.map((k) => qc.invalidateQueries({ queryKey: [k] })));
      return r ?? (true as T);
    } catch (e) {
      toast.error((e as Error).message);
      return undefined;
    } finally {
      setBusy(false);
    }
  };
  return { run, busy };
}

export interface Col<T> { header: ReactNode; cell: (row: T) => ReactNode; className?: string; align?: "right" }

/** Dense table for small, un-paged lists returned whole by the API. */
export function SimpleTable<T>({ rows, cols, rowKey, empty, emptyVariant = "no-records", onRowClick, caption }: {
  rows: T[]; cols: Col<T>[]; rowKey: (r: T, i: number) => string | number; empty?: ReactNode; emptyVariant?: EmptyVariant; onRowClick?: (r: T) => void; caption?: string;
}) {
  if (!rows.length) return <EmptyState variant={emptyVariant} className="py-7">{empty}</EmptyState>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr className="border-b text-left">
            {cols.map((c, i) => <th key={i} scope="col" className={cn("label px-3 py-1.5 font-medium whitespace-nowrap", c.align === "right" && "text-right", c.className)}>{c.header}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={rowKey(r, i)} className={cn("border-b last:border-b-0 align-top", onRowClick && "cursor-pointer hover:bg-muted/40")}
              onClick={onRowClick ? () => onRowClick(r) : undefined}
              tabIndex={onRowClick ? 0 : undefined} onKeyDown={onRowClick ? (e) => { if (e.key === "Enter") onRowClick(r); } : undefined}>
              {cols.map((c, j) => <td key={j} className={cn("px-3 py-1.5 min-w-0", c.align === "right" && "text-right tabular", c.className)}>{c.cell(r)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Loading / error / content switch for a query. */
export function QueryBody({ q, children, rows = 5 }: { q: { isLoading: boolean; isError: boolean; error: unknown; refetch: () => unknown; data: unknown }; children: () => ReactNode; rows?: number }) {
  if (q.isLoading) return <div className="p-3 space-y-2" aria-busy>{Array.from({ length: rows }).map((_, i) => <Skeleton key={i} className="h-7" />)}</div>;
  if (q.isError) return <ErrorState error={q.error} retry={() => q.refetch()} />;
  if (q.data === undefined || q.data === null) return null;
  return <>{children()}</>;
}

export function ConfirmDialog({ open, onOpenChange, title, children, confirmLabel = "Confirm", danger, onConfirm, busy }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; children: ReactNode; confirmLabel?: string; danger?: boolean; onConfirm: () => void; busy?: boolean;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title={title} size="sm"
      footer={<><Button onClick={() => onOpenChange(false)}>Cancel</Button><Button variant={danger ? "danger" : "primary"} loading={busy} onClick={onConfirm}>{confirmLabel}</Button></>}>
      <div className="text-sm text-fg-muted space-y-2">{children}</div>
    </Dialog>
  );
}

/** Explains why controls are disabled for this role. The backend enforces the same rule. */
export function ReadOnlyNote({ permission, what }: { permission: string; what: string }) {
  return (
    <p className="mb-3 flex items-center gap-2 rounded border border-border bg-muted/50 px-3 py-2 text-xs text-fg-muted" role="note">
      <Lock className="size-3.5 shrink-0" aria-hidden />
      Your role can view but not change {what} (requires the <code className="font-mono">{permission}</code> permission).
    </p>
  );
}

const OP: Record<string, { icon: typeof CheckCircle2; cls: string; label: string }> = {
  ok: { icon: CheckCircle2, cls: "text-ok", label: "OK" },
  warning: { icon: TriangleAlert, cls: "text-warn", label: "Warning" },
  error: { icon: CircleAlert, cls: "text-crit", label: "Error" },
  unknown: { icon: CircleHelp, cls: "text-unknown", label: "Unknown" },
};
/** Component status for S.A.M.'s own services (icon + text, never colour alone). */
export function OpStatus({ status, label }: { status: string; label?: string }) {
  const d = OP[status] ?? OP.unknown;
  const Icon = d.icon;
  return <span className={cn("inline-flex items-center gap-1 text-xs font-medium whitespace-nowrap", d.cls)}><Icon className="size-3.5" aria-hidden />{label ?? d.label}</span>;
}

export function YesNo({ value, yes = "Yes", no = "No", unknown = "Unknown" }: { value: boolean | null | undefined; yes?: string; no?: string; unknown?: string }) {
  if (value === true) return <OpStatus status="ok" label={yes} />;
  if (value === false) return <OpStatus status="error" label={no} />;
  return <OpStatus status="unknown" label={unknown} />;
}

/** Multi-select rendered as toggle chips. */
export function ChipSelect({ options, value, onChange, disabled, label }: { options: { value: string; label: string }[]; value: string[]; onChange: (v: string[]) => void; disabled?: boolean; label: string }) {
  return (
    <div className="flex flex-wrap gap-1.5" role="group" aria-label={label}>
      {options.map((o) => {
        const on = value.includes(o.value);
        return (
          <button key={o.value} type="button" disabled={disabled} aria-pressed={on}
            onClick={() => onChange(on ? value.filter((v) => v !== o.value) : [...value, o.value])}
            className={cn("rounded-full border px-2 py-0.5 text-xs font-medium disabled:opacity-50", on ? "border-accent bg-accent-soft text-accent" : "border-border text-fg-muted hover:bg-muted")}>
            {o.label}
          </button>
        );
      })}
      {!options.length && <span className="text-xs text-fg-subtle">None available</span>}
    </div>
  );
}

/** Free-text list editor (e-mail recipients, scope references…). */
export function TagInput({ value, onChange, placeholder, disabled, id }: { value: string[]; onChange: (v: string[]) => void; placeholder?: string; disabled?: boolean; id?: string }) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const parts = draft.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
    if (parts.length) onChange(Array.from(new Set([...value, ...parts])));
    setDraft("");
  };
  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded border border-border bg-surface px-1.5 py-1 focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/25">
      {value.map((v) => (
        <span key={v} className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-px text-xs">
          {v}
          {!disabled && <button type="button" aria-label={`Remove ${v}`} className="text-fg-subtle hover:text-fg" onClick={() => onChange(value.filter((x) => x !== v))}><X className="size-3" /></button>}
        </span>
      ))}
      <input id={id} disabled={disabled} value={draft} placeholder={value.length ? "" : placeholder} onChange={(e) => setDraft(e.target.value)} onBlur={add}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); } else if (e.key === "Backspace" && !draft && value.length) onChange(value.slice(0, -1)); }}
        className="flex-1 min-w-[120px] bg-transparent text-sm outline-none h-6 px-1" />
    </div>
  );
}

export function Toggle({ checked, onChange, label, disabled, hint }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean; hint?: ReactNode }) {
  return (
    <label className={cn("flex items-start gap-2 text-sm", disabled && "opacity-60")}>
      <input type="checkbox" className="mt-0.5 size-4 accent-[hsl(var(--accent))]" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>{label}{hint && <span className="block text-xs text-fg-subtle">{hint}</span>}</span>
    </label>
  );
}

export function formatBytes(n?: number | null): string {
  if (n === null || n === undefined) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${u[i]}`;
}
export function formatMs(ms?: number | null): string {
  if (ms === null || ms === undefined) return "—";
  return ms < 1000 ? `${ms} ms` : ms < 60_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}
/** <input type="datetime-local"> value <-> ISO helpers. */
export function toLocalInput(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
export function fromLocalInput(v: string): string | null {
  if (!v) return null;
  const d = new Date(v);
  return isNaN(d.getTime()) ? null : d.toISOString();
}

const RUN: Record<string, { status: string; label: string }> = {
  success: { status: "ok", label: "Success" }, partial: { status: "warning", label: "Partial" }, failed: { status: "error", label: "Failed" },
  abandoned: { status: "error", label: "Abandoned" }, running: { status: "unknown", label: "Running" }, skipped: { status: "unknown", label: "Skipped" },
  unsupported: { status: "unknown", label: "Unsupported" },
};
export function RunStatus({ status }: { status: string }) {
  const d = RUN[status] ?? { status: "unknown", label: status };
  return <OpStatus status={d.status} label={d.label} />;
}

export const CAPABILITY: Record<string, { label: string; status: string; help: string }> = {
  supported: { label: "Supported", status: "ok", help: "Collected through a documented vendor API." },
  limited: { label: "Supported with limitations", status: "warning", help: "Collected, with documented gaps (see note)." },
  licence_required: { label: "Licence required", status: "unknown", help: "Needs additional vendor licensing; reported as not applicable until available." },
  secondary_method: { label: "Secondary method", status: "unknown", help: "Needs a supplementary collector (e.g. SNMPv3, syslog, PowerShell) that is not in use." },
  unsupported: { label: "Not supported", status: "unknown", help: "The platform does not expose this. Never reported as healthy." },
  unknown: { label: "Unknown", status: "unknown", help: "Could not be determined." },
};
