import { useState } from "react";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { titleCase } from "@/lib/utils";
import { TagInput, Toggle } from "./shared";

/** Form generated from a connector's config JSON schema (pydantic) as served by /api/meta. */
interface Prop { type?: string; title?: string; description?: string; default?: unknown; enum?: string[]; anyOf?: Prop[]; items?: Prop; minimum?: number; maximum?: number }

function resolve(p: Prop): { type: string; nullable: boolean; enum?: string[]; items?: Prop } {
  if (p.anyOf) {
    const non = p.anyOf.filter((x) => x.type !== "null");
    const first = non[0] ?? {};
    return { type: non.length === 1 ? first.type ?? "string" : "json", nullable: non.length !== p.anyOf.length, enum: first.enum, items: first.items };
  }
  return { type: p.type ?? "json", nullable: false, enum: p.enum, items: p.items };
}

const ACRONYMS: Record<string, string> = { Tls: "TLS", Url: "URL", Ca: "CA", Id: "ID", Ids: "IDs", Vdom: "VDOM", Ipsec: "IPsec", Api: "API", Dep: "DEP", Sdwan: "SD-WAN", Vsan: "vSAN", Mfa: "MFA", Os: "OS" };
/** "Verify Tls" -> "Verify TLS": pydantic derives titles from field names. */
const pretty = (s: string) => s.split(" ").map((w) => ACRONYMS[w] ?? w).join(" ");

export function schemaDefaults(schema: any): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, p] of Object.entries<Prop>(schema?.properties ?? {})) if (p.default !== undefined) out[k] = p.default;
  return out;
}

function JsonField({ id, value, onChange, disabled }: { id: string; value: unknown; onChange: (v: unknown) => void; disabled?: boolean }) {
  const [text, setText] = useState(() => (value === undefined ? "" : JSON.stringify(value, null, 2)));
  const [bad, setBad] = useState(false);
  return (
    <>
      <Textarea id={id} disabled={disabled} className="font-mono text-xs" value={text} aria-invalid={bad}
        onChange={(e) => {
          setText(e.target.value);
          if (!e.target.value.trim()) { setBad(false); onChange(undefined); return; }
          try { onChange(JSON.parse(e.target.value)); setBad(false); } catch { setBad(true); }
        }} />
      {bad && <p role="alert" className="text-xs text-crit">Not valid JSON — the last valid value is kept.</p>}
    </>
  );
}

export function SchemaForm({ schema, value, onChange, disabled, errors }: {
  schema: any; value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; disabled?: boolean; errors?: Record<string, string>;
}) {
  const props = Object.entries<Prop>(schema?.properties ?? {});
  const required = new Set<string>(schema?.required ?? []);
  const set = (k: string, v: unknown) => {
    const n = { ...value };
    if (v === undefined || v === "") delete n[k]; else n[k] = v;
    onChange(n);
  };
  if (!props.length) return <p className="text-sm text-fg-muted">This integration has no configurable settings.</p>;
  return (
    <div className="space-y-3">
      {props.map(([k, p]) => {
        const r = resolve(p);
        const label = pretty(p.title ?? titleCase(k));
        const cur = value[k];
        const hint = <>{p.description}{p.description && p.default !== undefined && p.default !== null ? " · " : ""}{p.default !== undefined && p.default !== null && r.type !== "boolean" ? `default ${JSON.stringify(p.default)}` : ""}</>;
        if (r.type === "boolean") {
          return (
            <div key={k}>
              <Toggle label={label} hint={p.description} disabled={disabled} checked={Boolean(cur ?? p.default)} onChange={(v) => set(k, v)} />
              {k === "verify_tls" && cur === false && <p role="status" className="mt-1 text-xs text-warn">TLS certificate verification is off: S.A.M. will not check the server’s identity. This is shown as a warning on the integration and its runs; it does not fail collections or lower data assurance. Supplying your enterprise CA bundle is the better fix.</p>}
              {errors?.[k] && <p role="alert" className="text-xs text-crit">{errors[k]}</p>}
            </div>
          );
        }
        return (
          <Field key={k} label={label} required={required.has(k)} hint={hint} error={errors?.[k]}>{(id) =>
            r.enum ? (
              <Select id={id} disabled={disabled} value={String(cur ?? "")} onChange={(e) => set(k, e.target.value)}>
                {!required.has(k) && <option value="">—</option>}
                {r.enum.map((o) => <option key={o}>{o}</option>)}
              </Select>
            ) : r.type === "integer" || r.type === "number" ? (
              <Input id={id} type="number" disabled={disabled} min={p.minimum} max={p.maximum} step={r.type === "integer" ? 1 : "any"} value={cur === undefined || cur === null ? "" : String(cur)}
                onChange={(e) => set(k, e.target.value === "" ? undefined : Number(e.target.value))} />
            ) : r.type === "string" ? (
              <Input id={id} disabled={disabled} value={String(cur ?? "")} onChange={(e) => set(k, e.target.value)} autoComplete="off" spellCheck={false} />
            ) : r.type === "array" && (r.items?.type ?? "string") === "string" ? (
              <TagInput id={id} disabled={disabled} value={Array.isArray(cur) ? (cur as string[]) : []} onChange={(v) => set(k, v)} placeholder="Type a value and press Enter" />
            ) : (
              <JsonField id={id} disabled={disabled} value={cur} onChange={(v) => set(k, v)} />
            )}
          </Field>
        );
      })}
    </div>
  );
}

/** Maps a FastAPI 422 detail ([{loc, msg}]) to field errors. */
export function fieldErrors(detail: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (Array.isArray(detail)) for (const d of detail) if (d?.loc?.length) out[String(d.loc[d.loc.length - 1])] = d.msg;
  return out;
}
