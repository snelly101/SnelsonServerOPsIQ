/**
 * Time-limited exemptions for specific devices: the dialog that adds them from a list, and what a list shows
 * about a device that is exempt. An exemption is an ordinary, audited exclusion that names one device, the
 * check it is for, and the date it ends. Every one of them is listed on the Exemptions page.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { Column } from "@/components/table/DataTable";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/input";
import { RelativeTime } from "@/components/ui/misc";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { formatDate } from "@/lib/utils";

export const MAX_EXEMPTION_DAYS = 366;
export const EXEMPTION_PRESETS: [string, number][] = [["1 week", 7], ["2 weeks", 14], ["1 month", 30], ["3 months", 90], ["6 months", 182]];

/** What every list row carries about its exemption (all null / false when it has none). */
export interface ExemptFields {
  exempt: boolean; exemption_id: string | null; exempt_until: string | null; exempt_reason: string | null; exempt_by: string | null;
  exempt_since: string | null; exempt_device_only: boolean | null;
}
export interface ExemptScope { key: string; label: string; on: boolean }
export interface ExemptTarget { id: number; name: string }

/** "2026-12-21" for a number of days from now, in local time (the value of a date field). */
export function dateInDays(days: number, now = new Date()): string {
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + days);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** An exemption runs to the end of the day chosen, local time. Null when the date cannot be used. */
export function endOfDay(date: string, now = new Date()): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  if (!m) return null;
  const end = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59);
  if (isNaN(end.getTime()) || end <= now) return null;
  return end.getTime() - now.getTime() > MAX_EXEMPTION_DAYS * 86_400_000 ? null : end;
}

/** Why the chosen date cannot be used, or nothing when it can. */
export function dateProblem(date: string, now = new Date()): string | null {
  if (!date) return "Choose the date the exemption ends.";
  if (endOfDay(date, now)) return null;
  return date <= dateInDays(0, now) ? "The end date must be after today." : "An exemption can last a year at most.";
}

export function ExemptDialog({ what, devices, scopes, invalidate, onClose, onDone }: {
  /** what the devices are exempted from, for the title: "the spyware / grayware pattern check" */
  what: string; devices: ExemptTarget[]; scopes: ExemptScope[]; invalidate: string[]; onClose: () => void; onDone: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [date, setDate] = useState(dateInDays(30));
  const [reason, setReason] = useState("");
  const [on, setOn] = useState<Set<string>>(new Set(scopes.filter((s) => s.on).map((s) => s.key)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const problem = dateProblem(date);
  const valid = !problem && reason.trim().length >= 3 && on.size > 0;
  const save = async () => {
    const end = endOfDay(date);
    if (!end) return;
    setBusy(true); setError("");
    try {
      const r = await api.post<{ created: number; issues_closed: number }>("/exemptions", {
        scopes: [...on], record_ids: devices.map((d) => d.id), reason: reason.trim(), expires_at: end.toISOString() });
      toast.success(`${r.created} device${r.created === 1 ? "" : "s"} exempt until ${formatDate(end.toISOString())}.${r.issues_closed ? ` ${r.issues_closed} open issue${r.issues_closed === 1 ? "" : "s"} closed.` : ""}`);
      await Promise.all([...invalidate, "/exemptions", "/exclusions", "/issues"].map((k) => qc.invalidateQueries({ queryKey: [k] })));
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const names = devices.slice(0, 8).map((d) => d.name).join(", ") + (devices.length > 8 ? ` and ${devices.length - 8} more` : "");
  return (
    <Dialog open onOpenChange={onClose} title={`Exempt ${devices.length === 1 ? devices[0].name : `${devices.length} devices`} until a date`}
      description={<>Left out of {what} until the date you choose, then checked again automatically. Each exemption is recorded with your name and reason and listed on the <Link className="underline" to="/exemptions">Exemptions</Link> page.</>}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={save}>Exempt until {problem ? "…" : formatDate(endOfDay(date)!.toISOString())}</Button></>}>
      <div className="space-y-3">
        {devices.length > 1 && <p className="rounded border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-fg-muted">{names}</p>}
        {scopes.length > 1 && (
          <fieldset>
            <legend className="label mb-1">Exempt from</legend>
            {scopes.map((s) => (
              <label key={s.key} className="flex items-center gap-2 py-0.5 text-sm">
                <input type="checkbox" checked={on.has(s.key)} onChange={(e) => setOn((cur) => { const n = new Set(cur); if (e.target.checked) n.add(s.key); else n.delete(s.key); return n; })} />{s.label}
              </label>
            ))}
            {on.size === 0 && <p role="alert" className="text-xs text-crit">Choose at least one.</p>}
          </fieldset>
        )}
        <Field label="Until (end of that day)" required error={date && problem ? problem : undefined}>{(id) => (
          <div className="flex flex-wrap items-center gap-1.5">
            <Input id={id} type="date" className="w-44" value={date} min={dateInDays(1)} max={dateInDays(MAX_EXEMPTION_DAYS - 1)} onChange={(e) => setDate(e.target.value)} />
            {EXEMPTION_PRESETS.map(([label, days]) => <Button key={label} size="sm" variant={date === dateInDays(days) ? "primary" : "ghost"} onClick={() => setDate(dateInDays(days))}>{label}</Button>)}
          </div>
        )}</Field>
        <Field label="Reason" required hint="Shown wherever the exemption is listed, and in the audit history.">{(id) => <Textarea id={id} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Away on long-term leave; laptop is switched off until March" />}</Field>
        {error && <p role="alert" className="rounded border border-crit/30 bg-crit-soft px-2.5 py-1.5 text-xs text-crit">{error}</p>}
      </div>
    </Dialog>
  );
}

/** Ends an exemption early (it is kept in the history, never deleted). */
export function EndExemption({ id, name, invalidate, label = "End exemption" }: { id: string; name: string; invalidate: string[]; label?: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const end = async () => {
    setBusy(true);
    try {
      await api.del(`/exclusions/${id}`);
      toast.success(`Exemption ended: ${name} is checked again from now.`);
      await Promise.all([...invalidate, "/exemptions", "/exclusions"].map((k) => qc.invalidateQueries({ queryKey: [k] })));
      setAsk(false);
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button size="sm" onClick={(e) => { e.stopPropagation(); setAsk(true); }}>{label}</Button>
      {ask && (
        <Dialog open onOpenChange={() => setAsk(false)} title="End this exemption now?" size="sm"
          footer={<><Button onClick={() => setAsk(false)}>Keep it</Button><Button variant="primary" loading={busy} onClick={end}>End exemption</Button></>}>
          <p className="text-sm">{name} will be checked again straight away and may be reported. The exemption stays in the history.</p>
        </Dialog>
      )}
    </>
  );
}

/** Columns for a list of exempt devices: until when, why, who - and a button to end it early. */
export function exemptionColumns<T extends ExemptFields & { name: string }>(canEnd: boolean, invalidate: string[]): Column<T>[] {
  const none: ReactNode = <span className="text-fg-subtle">—</span>;
  return [
    { id: "exempt_until", header: "Exempt until", sortKey: "exempt_until", width: 190, cell: (r) => r.exempt_until
      ? <><span className="font-medium">{formatDate(r.exempt_until)}</span> <span className="text-xs text-fg-subtle">(<RelativeTime value={r.exempt_until} />)</span></>
      : <span className="text-warn">no end date</span> },
    { id: "exempt_reason", header: "Reason", width: 280, cell: (r) => r.exempt_reason ? <span className="text-xs">{r.exempt_reason}</span> : none },
    { id: "exempt_by", header: "Exempted by", sortKey: "exempt_by", width: 170, cell: (r) => r.exempt_by
      ? <span className="text-xs">{r.exempt_by}{r.exempt_since ? <span className="text-fg-subtle"> · {formatDate(r.exempt_since)}</span> : null}</span> : none },
    { id: "exempt_end", header: "", width: 150, align: "right", cell: (r) => !r.exemption_id ? null
      : r.exempt_device_only ? (canEnd ? <EndExemption id={r.exemption_id} name={r.name} invalidate={invalidate} /> : null)
      : <Link className="text-xs text-accent hover:underline" to="/exemptions?covers=" onClick={(e) => e.stopPropagation()}>covers more than this device</Link> },
  ];
}
