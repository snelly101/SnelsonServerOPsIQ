import { ArrowUpRight } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { Card, CardHeader } from "../ui/misc";

export interface TrendSeries {
  /** key in the row objects */
  key: string;
  label: string;
  /** CSS variable name of a design token, e.g. "--crit" */
  color: string;
  dashed?: boolean;
}
export type TrendRow = { day: string } & Record<string, number | string | null | undefined>;

const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const tick = (d: string) => dayFmt.format(new Date(d + "T00:00:00"));

function TipBox({ active, payload, label, unit, extra }: any) {
  if (!active || !payload?.length) return null;
  const row = payload[0].payload;
  return (
    <div className="rounded border border-border bg-raised px-2.5 py-1.5 text-xs shadow-pop">
      <div className="font-medium mb-1">{tick(label)}</div>
      {payload.map((p: any) => (
        <div key={p.dataKey} className="flex items-center gap-1.5 tabular">
          <span className="size-2 rounded-sm" style={{ background: p.color }} aria-hidden />
          <span className="text-fg-muted">{p.name}</span>
          <span className="ml-auto pl-3 font-medium">{p.value ?? "no data"}{p.value != null ? unit : ""}</span>
        </div>
      ))}
      {extra?.(row)}
    </div>
  );
}

/**
 * Daily trend chart. Gaps in the data stay gaps (connectNulls is off) - a day without a
 * recorded value is never drawn as if it were measured.
 */
export function TrendChart({ title, info, rows, series, kind = "line", unit = "", domain, to, extraTooltip, height = 180 }: {
  title: string; info?: ReactNode; rows: TrendRow[]; series: TrendSeries[]; kind?: "line" | "bar"; unit?: string;
  domain?: [number, number]; to?: string; extraTooltip?: (row: any) => ReactNode; height?: number;
}) {
  const has = rows.some((r) => series.some((s) => r[s.key] !== null && r[s.key] !== undefined));
  const common = { data: rows, margin: { top: 6, right: 8, bottom: 0, left: -18 } };
  const axes = (
    <>
      <CartesianGrid stroke="hsl(var(--chart-grid))" vertical={false} />
      <XAxis dataKey="day" tickFormatter={tick} tick={{ fontSize: 11, fill: "hsl(var(--fg-subtle))" }} tickLine={false} axisLine={{ stroke: "hsl(var(--border))" }} minTickGap={28} />
      <YAxis tick={{ fontSize: 11, fill: "hsl(var(--fg-subtle))" }} tickLine={false} axisLine={false} domain={domain ?? [0, "auto"]} allowDecimals={false} width={46} />
      <RTooltip content={<TipBox unit={unit} extra={extraTooltip} />} cursor={{ stroke: "hsl(var(--border-strong))", fill: "hsl(var(--muted) / 0.5)" }} />
      {series.length > 1 && <Legend iconType="plainline" iconSize={10} wrapperStyle={{ fontSize: 11, paddingTop: 2 }} formatter={(v) => <span className="text-fg-muted">{v}</span>} />}
    </>
  );
  const latest = [...rows].reverse().find((r) => series.some((s) => r[s.key] != null));
  const summary = has && latest ? `${title}. Latest (${tick(latest.day)}): ${series.map((s) => `${s.label} ${latest[s.key] ?? "no data"}${unit}`).join(", ")}.` : `${title}. No history recorded yet.`;
  return (
    <Card>
      <CardHeader title={title} info={info}
        actions={to && <Link to={to} className="inline-flex items-center gap-0.5 text-xs text-accent hover:underline">View records <ArrowUpRight className="size-3" aria-hidden /></Link>} />
      <div className="px-2 pt-2 pb-1" role="img" aria-label={summary}>
        {!has ? (
          <div className="flex items-center justify-center text-xs text-fg-subtle text-center px-4" style={{ height }}>
            No history recorded yet. Daily statistics are written as collections and the daily report run.
          </div>
        ) : (
          <ResponsiveContainer width="100%" height={height}>
            {kind === "bar" ? (
              <BarChart {...common} barGap={1}>
                {axes}
                {series.map((s) => <Bar key={s.key} dataKey={s.key} name={s.label} fill={`hsl(var(${s.color}))`} radius={[2, 2, 0, 0]} maxBarSize={14} isAnimationActive={false} />)}
              </BarChart>
            ) : (
              <LineChart {...common}>
                {axes}
                {series.map((s) => (
                  <Line key={s.key} type="monotone" dataKey={s.key} name={s.label} stroke={`hsl(var(${s.color}))`} strokeWidth={1.75} strokeDasharray={s.dashed ? "4 3" : undefined}
                    dot={rows.length < 15 ? { r: 2 } : false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
                ))}
              </LineChart>
            )}
          </ResponsiveContainer>
        )}
      </div>
    </Card>
  );
}

/** Proportional bar of check states with a text legend (counts are always spelled out). */
export function StateBar({ counts, order, className }: { counts: Record<string, number>; order: { key: string; label: string; color: string }[]; className?: string }) {
  const total = order.reduce((a, o) => a + (counts[o.key] ?? 0), 0);
  return (
    <div className={className}>
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
        {total > 0 && order.map((o) => (counts[o.key] ? <div key={o.key} style={{ width: `${(counts[o.key] * 100) / total}%`, background: `hsl(var(${o.color}))` }} className="border-r border-surface last:border-0" /> : null))}
      </div>
    </div>
  );
}
