import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

const dtf = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" });
const df = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

export function formatDateTime(v?: string | null): string {
  if (!v) return "—";
  const d = new Date(v);
  return isNaN(d.getTime()) ? "—" : dtf.format(d);
}
export function formatDate(v?: string | null): string {
  if (!v) return "—";
  const d = new Date(v);
  return isNaN(d.getTime()) ? "—" : df.format(d);
}

/** "5 min ago" / "in 3 h". Returns "never" for empty input. */
export function relativeTime(v?: string | null, now: number = Date.now()): string {
  if (!v) return "never";
  const t = new Date(v).getTime();
  if (isNaN(t)) return "—";
  const s = Math.round((t - now) / 1000);
  const abs = Math.abs(s);
  const fmt = (n: number, u: string) => (s < 0 ? `${n} ${u} ago` : `in ${n} ${u}`);
  if (abs < 45) return s < 0 ? "just now" : "in a moment";
  if (abs < 3600) return fmt(Math.round(abs / 60), "min");
  if (abs < 86400) return fmt(Math.round(abs / 3600), "h");
  if (abs < 86400 * 60) return fmt(Math.round(abs / 86400), "d");
  return fmt(Math.round(abs / (86400 * 30)), "mo");
}

export function formatMinutes(m?: number | null): string {
  if (m === null || m === undefined) return "—";
  if (m < 60) return `${m} min`;
  if (m < 1440) return `${Math.round(m / 6) / 10} h`;
  return `${Math.round(m / 144) / 10} d`;
}

export function formatNumber(n?: number | null): string {
  return n === null || n === undefined ? "—" : new Intl.NumberFormat("en-GB").format(n);
}

export function titleCase(s: string): string {
  return s.replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function toQuery(params: Record<string, unknown>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}
