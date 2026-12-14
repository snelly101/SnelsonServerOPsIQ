/**
 * Every exemption in one place: each device that has been individually exempted from a check or list -
 * from a screen, from an issue or under Policies - with what it is exempt from, why, by whom and until when.
 */
import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DataTable, type Column, type FilterDef, type QuickFilter } from "@/components/table/DataTable";
import { parseTableState, writeTableState } from "@/components/table/state";
import { Tooltip } from "@/components/ui/tooltip";
import { Badge, PageHeader, RelativeTime } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDate, formatNumber } from "@/lib/utils";
import { EndExemption } from "./domain/exemptions";

export interface ExemptionRow {
  id: string; covers: "device" | "pattern"; device: string; asset_id: string | null; source_record_id: number | null; name_pattern: string | null;
  source: string | null; integration_type: string | null; kind: string; check_keys: string[]; exempt_from: string[]; exempt_from_text: string;
  /** what to filter by, in step with exempt_from */
  exempt_from_keys: string[];
  reason: string; owner_name: string; added_by: string; added_at: string | null; expires_at: string | null; days_left: number | null;
  ending_soon: boolean; status: "active" | "expired" | "ended"; active: boolean;
}
export interface ExemptFromOption { value: string; label: string; count: number }
interface Summary { active: number; ending_soon: number; by_pattern: number; exempt_from_options?: ExemptFromOption[] }

/** The choices of the "Exempt from" filter: what the listed exemptions are exempt from, with how many each.
 *  A choice already made stays in the list even when nothing matches it any more, so it can be seen and cleared. */
export function exemptFromChoices(options: ExemptFromOption[] | undefined, selected: string | undefined): { value: string; label: string }[] {
  const out = (options ?? []).map((o) => ({ value: o.value, label: `${o.label} (${o.count})` }));
  if (selected && !out.some((o) => o.value === selected)) out.push({ value: selected, label: `${selected.replace(/^kind:/, "").replace(/_/g, " ")} (0)` });
  return out;
}

/** How long an exemption has left, in words - or what became of it. */
export function timeLeft(r: Pick<ExemptionRow, "status" | "days_left" | "expires_at">): { text: string; tone: "ok" | "warn" | "muted" } {
  if (r.status === "ended") return { text: "Ended early", tone: "muted" };
  if (r.status === "expired") return { text: "Expired", tone: "muted" };
  if (r.days_left === null) return { text: "No end date", tone: "warn" };
  if (r.days_left < 1) return { text: "Ends today", tone: "warn" };
  const days = Math.round(r.days_left);
  return { text: `${days} day${days === 1 ? "" : "s"} left`, tone: r.days_left <= 14 ? "warn" : "ok" };
}

/** "3 exemptions are in force; 1 ends within 14 days." */
export function exemptionSummaryLine(s: Summary): string {
  if (!s.active) return "No device is individually exempt from anything at the moment.";
  const soon = s.ending_soon ? `; ${formatNumber(s.ending_soon)} end${s.ending_soon === 1 ? "s" : ""} within 14 days` : "";
  return `${formatNumber(s.active)} exemption${s.active === 1 ? " is" : "s are"} in force${soon}.`;
}

const TONE = { ok: "text-ok", warn: "text-warn", muted: "text-fg-subtle" };
const REFRESH = ["/exemptions", "/security/trend-agents", "/asset-register/comparison"];
const FILTER_KEYS = ["exempt_from", "status", "covers"];
const DEFAULTS = { filters: { status: "active", covers: "device" }, sort: "expires_at" };

export function Exemptions() {
  const { can } = useAuth();
  const canEnd = can("policies.write");
  const summary = useQuery<{ summary: Summary }>({ queryKey: ["/exemptions", "summary"], queryFn: () => api.get("/exemptions", { page_size: 1 }) }).data?.summary;
  // The "Exempt from" choices follow what is listed (the other filters and the search), each with its count.
  const [sp, setSp] = useSearchParams();
  const state = useMemo(() => parseTableState(sp, FILTER_KEYS, DEFAULTS), [sp]);
  const inView = { status: state.filters.status, covers: state.filters.covers, q: state.q || undefined, page_size: 1 };
  const options = useQuery<{ summary: Summary }>({ queryKey: ["/exemptions", "options", inView], queryFn: () => api.get("/exemptions", inView), placeholderData: (prev) => prev }).data?.summary.exempt_from_options;
  const picked = state.filters.exempt_from;
  const filterBy = (value: string) => setSp(writeTableState(sp, { ...state, page: 1, filters: { ...state.filters, exempt_from: picked === value ? "" : value } }, FILTER_KEYS), { replace: true });
  const columns: Column<ExemptionRow>[] = [
    { id: "device", header: "Device", sortKey: "name", pinned: true, minWidth: 190, cell: (r) => r.asset_id
      ? <Link className="font-medium text-accent hover:underline" to={`/assets/${r.asset_id}`} onClick={(e) => e.stopPropagation()}>{r.device}</Link>
      : r.source_record_id ? <Link className="font-medium hover:underline" to={`/records/${r.source_record_id}`} onClick={(e) => e.stopPropagation()}>{r.device}</Link>
      : <><code className="font-mono text-xs">{r.name_pattern}</code> <Badge tone="outline">name pattern</Badge></> },
    { id: "from", header: "Exempt from", sortKey: "exempt_from_text", width: 330, cell: (r) => (
      <span className="text-xs">{r.exempt_from.map((x, i) => {
        const value = r.exempt_from_keys[i];
        const on = picked === value;
        return (
          <Tooltip key={value} content={on ? "Showing only exemptions from this. Select to show them all again." : "Show only exemptions from this"}>
            <button type="button" aria-pressed={on} className={`block text-left hover:underline ${on ? "font-semibold text-accent" : ""}`} onClick={(e) => { e.stopPropagation(); filterBy(value); }}>{x}</button>
          </Tooltip>);
      })}</span>) },
    { id: "until", header: "Until", sortKey: "expires_at", width: 130, cell: (r) => r.expires_at ? formatDate(r.expires_at) : <span className="text-warn">no end date</span> },
    { id: "left", header: "Time left", sortKey: "days_left", width: 120, cell: (r) => { const t = timeLeft(r); return <span className={`text-xs font-medium ${TONE[t.tone]}`}>{t.text}</span>; } },
    { id: "reason", header: "Reason", width: 300, cell: (r) => <span className="text-xs">{r.reason}</span> },
    { id: "by", header: "Added by", sortKey: "added_by", width: 160, cell: (r) => <span className="text-xs">{r.added_by}</span> },
    { id: "added", header: "Added", sortKey: "added_at", width: 120, cell: (r) => <RelativeTime value={r.added_at} /> },
    { id: "source", header: "Source", sortKey: "source", width: 160, defaultHidden: true, cell: (r) => r.source ?? <span className="text-fg-subtle">—</span> },
    { id: "kind", header: "Kind", sortKey: "kind", width: 180, defaultHidden: true, cell: (r) => r.kind.replace(/_/g, " ") },
    { id: "end", header: "", width: 130, align: "right", cell: (r) => canEnd && r.active ? <EndExemption id={r.id} name={r.device} invalidate={REFRESH} label="End" /> : null },
  ];
  const filters: FilterDef[] = [
    { key: "exempt_from", label: "Exempt from", type: "select", options: exemptFromChoices(options, picked) },
    { key: "status", label: "Show", type: "select", options: [{ value: "active", label: "In force" }, { value: "ending", label: "Ending within 14 days" }, { value: "past", label: "Expired or ended" }] },
    { key: "covers", label: "Covers", type: "select", options: [{ value: "device", label: "One device" }, { value: "pattern", label: "Devices by name pattern" }] },
  ];
  const quickFilters: QuickFilter[] = [
    { id: "ending", label: "Ending within 14 days", filters: { status: "ending", covers: "device" }, count: summary?.ending_soon },
    { id: "past", label: "Expired or ended", filters: { status: "past", covers: "device" } },
    { id: "pattern", label: "By name pattern", filters: { status: "active", covers: "pattern" }, count: summary?.by_pattern },
  ];
  return (
    <>
      <PageHeader title="Exemptions" description="Every device that has been individually exempted from a check or list, whichever screen it was added on: what it is exempt from, why, by whom, and until when. An exemption with an end date stops by itself on that date and the device is checked again." />
      <p className="mb-2 text-sm text-fg-muted">{summary ? exemptionSummaryLine(summary) : " "}</p>
      <DataTable<ExemptionRow> tableId="exemptions" endpoint="/exemptions" columns={columns} rowKey={(r) => r.id} filters={filters} quickFilters={quickFilters}
        defaultFilters={DEFAULTS.filters} defaultSort={DEFAULTS.sort} searchable="Search device, check, reason or person" exportName="opsiq-exemptions"
        emptyVariant="no-records" emptyTitle="No exemptions" emptyBody="Nothing matches. Exemptions are added from a list - tick a device on an Endpoint Protection tab or on the Asset List and choose “Exempt until…” - from an issue (“Exclude from check”), or under Thresholds & Policies." />
      <p className="mt-2 text-2xs text-fg-subtle">
        Narrow the list with “Exempt from” - it offers each check or list the exemptions shown are for, with how many - or select an entry in the “Exempt from” column to show only those. Add a time-limited exemption where the device is listed: Endpoint Protection (agent and spyware / grayware tabs) and Asset List → Entra ID &amp; Intune match. Exemptions made from an issue or under <Link className="underline" to="/admin/policies?tab=exclusions">Thresholds &amp; Policies</Link> for a single device are listed here too.
        Exclusions that cover devices by name pattern are a policy rather than an exemption for one device; choose Covers → Devices by name pattern to see them. Ending an exemption keeps it in the history.
      </p>
    </>
  );
}
