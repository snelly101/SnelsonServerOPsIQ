/**
 * The asset list compared with Microsoft Entra ID and Intune: one row per device that is not in all
 * three, with a dot for each. Green: it is there. Red: it is missing. Hollow grey: not known - that
 * source has not been read, so nothing is claimed about it.
 */
import { useQuery } from "@tanstack/react-query";
import { CalendarClock } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DataTable, type Column, type FilterDef, type QuickFilter } from "@/components/table/DataTable";
import { parseTableState } from "@/components/table/state";
import { Button } from "@/components/ui/button";
import { RelativeTime } from "@/components/ui/misc";
import { Tooltip } from "@/components/ui/tooltip";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatNumber } from "@/lib/utils";
import { ExemptDialog, exemptionColumns, type ExemptFields } from "./exemptions";

export type Presence = boolean | null;
export interface SourceState {
  key: string; label: string; state: "ok" | "partial" | "stale" | "never" | "not_configured"; known: boolean; explanation: string;
  instances: string[]; as_of: string | null;
  upload?: { filename: string; uploaded_at: string; uploaded_by: string; rows: number; age_days: number } | null;
  expect_new_file_every_days?: number;
}
export interface MatchSummary {
  listed: number; in_all_three: number; missing_from_assets: number; missing_from_entra: number; missing_from_intune: number;
  left_out_by_type: number; left_out_by_location: number; assets_compared: number; excluded_types: string[];
  sources: Record<"assets" | "entra" | "intune", SourceState>; blocked: { source: string; reason: string } | null;
  exempt_hidden?: number;
}
interface MatchRow extends ExemptFields {
  /** the record an exemption added from this row names */
  record_id: number;
  id: string; name: string; in_assets: Presence; in_entra: Presence; in_intune: Presence; missing: string[]; missing_from: string; missing_count: number;
  asset_type: string | null; asset_sub_type: string | null; assigned: boolean | null; assigned_to: string | null;
  os: string | null; model: string | null; manufacturer: string | null; serial_number: string | null; intune_name: string | null; entra_name: string | null;
  intune_last_sync_at: string | null; ownership: string | null; entra_last_sign_in_at: string | null; entra_enabled: boolean | null; entra_join_type: string | null;
  intune_entries: number; entra_entries: number; matched_by: string | null;
  asset_record_id: number | null; intune_record_id: number | null; entra_record_id: number | null;
}

/** What a dot says, in words - for the tooltip and for anyone who cannot tell the colours apart. */
export function presenceLabel(present: Presence, source: string): string {
  if (present === null) return `Not known: ${source} has not been read`;
  return present ? `In ${source}` : `Missing from ${source}`;
}

export function PresenceDot({ present, source, to, entries }: { present: Presence; source: string; to?: string | null; entries?: number }) {
  const label = presenceLabel(present, source) + (entries && entries > 1 ? ` (${entries} entries)` : "");
  const dot = present === null
    ? <span className="inline-block size-3 rounded-full border-2 border-unknown" />
    : <span className={`inline-block size-3 rounded-full ${present ? "bg-ok" : "bg-crit"}`} />;
  const body = <span role="img" aria-label={label} className="inline-flex size-6 items-center justify-center">{dot}</span>;
  return <Tooltip content={to ? `${label}. Select to open its record.` : label}>{to ? <Link to={to} onClick={(e) => e.stopPropagation()}>{body}</Link> : body}</Tooltip>;
}

/** Warnings about the data behind the comparison: what is stale, incomplete or not known. */
export function sourceWarnings(sources: MatchSummary["sources"] | undefined): string[] {
  if (!sources) return [];
  const out: string[] = [];
  for (const s of [sources.assets, sources.entra, sources.intune]) {
    if (s.state === "stale") out.push(s.key === "assets"
      ? `The asset list is out of date: ${s.explanation.replace(/^[^:]*: /, "")}. Upload a new one on the Assets integration.`
      : `${s.label} data is stale (${s.explanation}): a device shown as missing from ${s.label} may have been added since.`);
    else if (s.state === "partial") out.push(`The latest ${s.label} read was incomplete (${s.explanation}): a device shown as missing from ${s.label} may simply not have been read.`);
    else if (!s.known && s.key === "entra") out.push(`${s.label} has not been read (${s.explanation}), so its column shows “not known” for every device.`);
  }
  return out;
}

/** "42 devices are not in all three. 1,204 are, and are not listed." */
export function matchCountLine(s: MatchSummary): string {
  const n = (v: number) => formatNumber(v);
  const head = s.listed === 0 ? "Every compared device is in all three." : `${n(s.listed)} device${s.listed === 1 ? " is" : "s are"} not in all three`;
  if (s.listed === 0) return `${head} ${n(s.in_all_three)} checked.`;
  const parts = [
    s.missing_from_assets ? `${n(s.missing_from_assets)} missing from Assets` : "",
    s.missing_from_entra ? `${n(s.missing_from_entra)} from Entra ID` : "",
    s.missing_from_intune ? `${n(s.missing_from_intune)} from Intune` : "",
  ].filter(Boolean);
  return `${head}: ${parts.join(", ")}. ${n(s.in_all_three)} ${s.in_all_three === 1 ? "is" : "are"} in all three and ${s.in_all_three === 1 ? "is" : "are"} not listed.`;
}

const FILTER_KEYS = ["missing", "asset_type", "exempt"];
const REFRESH = ["/asset-register/comparison"];

export function AssetsMatch() {
  const { can } = useAuth();
  const canExempt = can("policies.write");
  const [sp] = useSearchParams();
  const state = useMemo(() => parseTableState(sp, FILTER_KEYS, {}), [sp]);
  const exemptView = state.filters.exempt === "true";
  const [exempting, setExempting] = useState<{ rows: MatchRow[]; clear: () => void } | null>(null);
  const params = { ...state.filters, q: state.q || undefined, page_size: 1 };
  const summary = useQuery<{ summary: MatchSummary }>({ queryKey: ["/asset-register/comparison", params], queryFn: () => api.get("/asset-register/comparison", params) }).data?.summary;
  const none = <span className="text-fg-subtle">—</span>;
  const rec = (id: number | null) => (id ? `/records/${id}` : null);
  const columns: Column<MatchRow>[] = [
    { id: "name", header: "Device", sortKey: "name", pinned: true, minWidth: 200, cell: (r) => (
      <>
        <span className="font-medium">{r.name}</span>
        {r.intune_name && r.intune_name !== r.name && <span className="block text-xs text-fg-subtle">Intune name: {r.intune_name}</span>}
      </>) },
    { id: "assets", header: "Assets", sortKey: "in_assets", width: 90, cell: (r) => <PresenceDot present={r.in_assets} source="Assets" to={rec(r.asset_record_id)} /> },
    { id: "entra", header: "Entra ID", sortKey: "in_entra", width: 90, cell: (r) => <PresenceDot present={r.in_entra} source="Entra ID" to={rec(r.entra_record_id)} entries={r.entra_entries} /> },
    { id: "intune", header: "Intune", sortKey: "in_intune", width: 90, cell: (r) => <PresenceDot present={r.in_intune} source="Intune" to={rec(r.intune_record_id)} entries={r.intune_entries} /> },
    { id: "missing", header: "Missing from", sortKey: "missing_count", width: 170, cell: (r) => <span className="text-xs text-crit">{r.missing_from}</span> },
    { id: "type", header: "Type (asset list)", sortKey: "asset_type", width: 150, cell: (r) => r.asset_type ? <span className="text-xs">{r.asset_type}{r.asset_sub_type ? ` · ${r.asset_sub_type}` : ""}</span> : none },
    { id: "os", header: "Operating system", sortKey: "os", width: 150, cell: (r) => r.os ? <span className="text-xs">{r.os}</span> : none },
    { id: "model", header: "Model", sortKey: "model", width: 170, cell: (r) => r.model ? <span className="text-xs">{[r.manufacturer, r.model].filter(Boolean).join(" ")}</span> : none },
    { id: "intune_seen", header: "Intune last check-in", sortKey: "intune_last_sync_at", width: 160, cell: (r) => r.intune_last_sync_at ? <RelativeTime value={r.intune_last_sync_at} /> : none },
    { id: "entra_seen", header: "Entra last sign-in", sortKey: "entra_last_sign_in_at", width: 160, cell: (r) => r.entra_last_sign_in_at ? <RelativeTime value={r.entra_last_sign_in_at} /> : none },

    // detail, off by default (Columns button)
    { id: "serial", header: "Serial number (Intune)", sortKey: "serial_number", width: 180, defaultHidden: true, cell: (r) => r.serial_number ? <span className="font-mono text-xs">{r.serial_number}</span> : none },
    { id: "entra_name", header: "Entra ID name", sortKey: "entra_name", width: 180, defaultHidden: true, cell: (r) => r.entra_name ?? none },
    { id: "entra_enabled", header: "Enabled in Entra ID", sortKey: "entra_enabled", width: 150, defaultHidden: true, cell: (r) => r.entra_enabled === null ? none : r.entra_enabled ? "Yes" : "No" },
    { id: "join", header: "Entra join type", sortKey: "entra_join_type", width: 140, defaultHidden: true, cell: (r) => r.entra_join_type ?? none },
    { id: "ownership", header: "Ownership (Intune)", sortKey: "ownership", width: 150, defaultHidden: true, cell: (r) => r.ownership ?? none },
    { id: "assigned", header: "With someone (asset list)", sortKey: "assigned", width: 190, defaultHidden: true, cell: (r) => r.assigned === null ? none : r.assigned_to ?? (r.assigned ? "Yes" : "No") },
    { id: "matched", header: "Matched by", sortKey: "matched_by", width: 130, defaultHidden: true, cell: (r) => r.matched_by ?? none },
  ];
  const filters: FilterDef[] = [
    { key: "missing", label: "Missing from", type: "select", options: [{ value: "assets", label: "Assets" }, { value: "entra", label: "Entra ID" }, { value: "intune", label: "Intune" }] },
    { key: "exempt", label: "Show exempt", type: "checkbox", placeholder: "List the devices that are exempt from this comparison instead - each with who exempted it, why and until when." },
  ];
  const shown = exemptView ? [columns[0], ...exemptionColumns<MatchRow>(canExempt, REFRESH), ...columns.slice(1)] : columns;
  const quickFilters: QuickFilter[] = [
    { id: "no-assets", label: "Not in Assets", filters: { missing: "assets" } },
    { id: "no-entra", label: "Not in Entra ID", filters: { missing: "entra" } },
    { id: "no-intune", label: "Not in Intune", filters: { missing: "intune" } },
  ];
  const assets = summary?.sources.assets;
  const warnings = sourceWarnings(summary?.sources);
  const blocked = summary?.blocked;
  const leftOut = summary ? [
    summary.excluded_types.length ? `assets of type ${summary.excluded_types.join(", ")} (${formatNumber(summary.left_out_by_type)})` : "",
    summary.left_out_by_location ? `assets with a location - in store, in transit, disposed (${formatNumber(summary.left_out_by_location)})` : "",
  ].filter(Boolean) : [];
  return (
    <>
      {blocked && <p role="status" className="mb-2 rounded border border-warn/40 bg-warn-soft px-3 py-2 text-xs text-warn">Nothing can be compared yet. {blocked.reason}</p>}
      {warnings.map((w) => <p key={w} role="status" className="mb-2 rounded border border-warn/40 bg-warn-soft px-3 py-2 text-xs text-warn">{w}</p>)}
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-fg-muted">{summary && !blocked ? (exemptView ? `${formatNumber(summary.exempt_hidden ?? 0)} device${summary.exempt_hidden === 1 ? " is" : "s are"} exempt from this comparison.` : matchCountLine(summary)) : " "}</p>
        {assets?.upload && <p className="text-xs text-fg-subtle">Asset list: {assets.upload.filename}, uploaded <RelativeTime value={assets.upload.uploaded_at} />{assets.upload.uploaded_by ? ` by ${assets.upload.uploaded_by}` : ""}</p>}
      </div>
      <DataTable<MatchRow> tableId="assets-entra-intune" endpoint="/asset-register/comparison" columns={shown} rowKey={(r) => r.id} filters={filters} quickFilters={quickFilters}
        defaultSort="name" searchable="Search name, type, model or serial number" exportName="opsiq-assets-entra-intune"
        selectable={canExempt && !exemptView}
        bulkActions={(rows, clear) => <Button size="sm" onClick={() => setExempting({ rows, clear })}><CalendarClock />Exempt until…</Button>}
        emptyVariant="no-records"
        emptyTitle={blocked ? "Nothing to compare yet" : exemptView ? "No device is exempt" : "Nothing is missing"}
        emptyBody={blocked ? blocked.reason : exemptView ? "No device is exempt from this comparison. To exempt one, untick “Show exempt”, tick the device and choose “Exempt until…”."
          : "Every device that is compared is in the asset list, in Entra ID and in Intune - or nothing matches the current filters."} />
      {exempting && <ExemptDialog what="the comparison of the asset list with Entra ID and Intune" devices={exempting.rows.map((r) => ({ id: r.record_id, name: r.name }))} invalidate={REFRESH}
        scopes={[{ key: "asset_comparison", label: "Asset list comparison", on: true }]} onClose={() => setExempting(null)} onDone={() => { exempting.clear(); setExempting(null); }} />}
      {!exemptView && !!summary?.exempt_hidden && <p className="mt-2 text-xs text-fg-muted">{formatNumber(summary.exempt_hidden)} device{summary.exempt_hidden === 1 ? " is" : "s are"} exempt from this comparison and not listed: tick “Show exempt” to see {summary.exempt_hidden === 1 ? "it" : "them"}, or open <Link className="underline" to="/exemptions">all exemptions</Link>.</p>}
      <p className="mt-2 text-2xs text-fg-subtle">
        A device is listed when it is missing from the asset list, Entra ID or Intune; one found in all three is not shown. An asset is matched by its name: for Apple devices that is the serial number, looked up against the serial number Intune holds; for other computers it is the computer name.
        Entra ID holds no serial numbers, so a device there is tied to its Intune entry, or failing that matched by name. A hollow grey dot means “not known”, not “missing”.
        {leftOut.length > 0 && <> Not compared: {leftOut.join("; ")}, and anything in Entra ID or Intune that matches them.</>}
      </p>
    </>
  );
}

