import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { Card, CardHeader, PageHeader } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useMeta } from "@/lib/queries";
import { OpStatus, QueryBody, ReadOnlyNote, useAct } from "./shared";

const DEFAULT_PATTERN = "^[A-Za-z0-9][A-Za-z0-9\\-_/#]{1,62}$";

export function Settings() {
  const { can } = useAuth();
  const edit = can("settings.write");
  const q = useQuery<any>({ queryKey: ["/settings"], queryFn: () => api.get("/settings") });
  const meta = useMeta();
  const act = useAct();
  const [hd, setHd] = useState({ number_pattern: "", url_template: "" });
  const [sample, setSample] = useState("INC-104233");
  const [thr, setThr] = useState("0.85");
  const [hour, setHour] = useState("14");
  const [vdiPrefixes, setVdiPrefixes] = useState("");
  const [vdiDays, setVdiDays] = useState("7");
  const comps = useQuery<any>({ queryKey: ["/security/trend-components"], queryFn: () => api.get("/security/trend-components") });
  const [refAgent, setRefAgent] = useState({ server: "", workstation: "" });
  const [refComp, setRefComp] = useState<Record<string, string>>({});
  const [cur, setCur] = useState<Record<string, string>>({ server_agent: "7", server_comp: "48", server_ver: "2", server_aver: "2", server_online: "7", workstation_online: "7", server_conline: "7", workstation_conline: "7", workstation_agent: "7", workstation_comp: "48", workstation_ver: "2", workstation_aver: "2" });
  useEffect(() => {
    if (!q.data) return;
    const rv = q.data.trend_reference_versions?.value ?? {};
    setRefAgent({ server: rv.agent?.server ?? "", workstation: rv.agent?.workstation ?? "" });
    setRefComp({ ...(rv.components ?? {}) });
    const tc = q.data.trend_currency?.value ?? {};
    setCur({ server_agent: String(tc.server?.agent_days ?? 7), server_comp: String(tc.server?.component_hours ?? 48),
      workstation_agent: String(tc.workstation?.agent_days ?? 7), workstation_comp: String(tc.workstation?.component_hours ?? 48),
      server_ver: String(tc.server?.component_versions_behind ?? 2), workstation_ver: String(tc.workstation?.component_versions_behind ?? 2),
      server_aver: String(tc.server?.agent_versions_behind ?? 2), workstation_aver: String(tc.workstation?.agent_versions_behind ?? 2),
      server_online: String(tc.server?.agent_online_days ?? 7), workstation_online: String(tc.workstation?.agent_online_days ?? 7),
      server_conline: String(tc.server?.component_online_days ?? 7), workstation_conline: String(tc.workstation?.component_online_days ?? 7) });
    setVdiPrefixes((q.data.vdi?.value?.name_prefixes ?? []).join("\n"));
    setVdiDays(String(q.data.vdi?.value?.purge_superseded_after_days ?? 7));
    setHd({ number_pattern: q.data.helpdesk?.value?.number_pattern ?? "", url_template: q.data.helpdesk?.value?.url_template ?? "" });
    setThr(String(q.data.correlation?.value?.auto_link_threshold ?? 0.85));
    setHour(String(q.data.daily_review?.value?.reminder_hour ?? 14));
  }, [q.data]);
  const curBad = (v: string, max: number) => { const n = Number(v); return v.trim() === "" || !Number.isInteger(n) || n < 0 || n > max; };
  let re: RegExp | null = null;
  let reErr = "";
  try { re = new RegExp(hd.number_pattern || DEFAULT_PATTERN); } catch (e) { reErr = (e as Error).message; }
  const tplBad = !!hd.url_template && !/^https?:\/\//i.test(hd.url_template);
  const matches = re ? re.test(sample.trim()) : false;
  const put = (key: string, value: Record<string, unknown>, msg: string) => act.run(() => api.put(`/settings/${key}`, { value: { ...(q.data?.[key]?.value ?? {}), ...value } }), msg, ["/settings"]);
  const t = Number(thr), h = Number(hour);
  const prefixList = [...new Set(vdiPrefixes.split(/[\n,]/).map((x) => x.trim()).filter(Boolean))];
  const shortPrefix = prefixList.find((x) => x.length < 2);
  const vd = Number(vdiDays);
  const vdiValid = !shortPrefix && prefixList.length <= 50 && Number.isInteger(vd) && vd >= 0 && vd <= 3650;
  return (
    <>
      <PageHeader title="System Settings" description="Application-wide behaviour. Deployment settings such as the Entra tenant, outbound network policy and SMTP server are part of the server's environment configuration and are not editable here." />
      {!edit && <ReadOnlyNote permission="settings.write" what="system settings" />}
      <QueryBody q={q}>{() => (
        <div className="grid gap-3 xl:grid-cols-2">
          <Card>
            <CardHeader title="Helpdesk ticket references" description="S.A.M. records references to tickets engineers log in the existing helpdesk. It never creates tickets, and a ticket reference never resolves an issue." />
            <div className="p-3.5 space-y-3">
              <Field label="Ticket number format (regular expression)" hint={`Leave blank for the default: ${DEFAULT_PATTERN}`} error={reErr ? `Invalid expression: ${reErr}` : undefined}>{(i) =>
                <Input id={i} className="font-mono" disabled={!edit} placeholder={DEFAULT_PATTERN} value={hd.number_pattern} onChange={(e) => setHd({ ...hd, number_pattern: e.target.value })} />}</Field>
              <Field label="Ticket URL template" hint="Optional. {number} is replaced by the ticket number, e.g. https://helpdesk.example.com/tickets/{number}" error={tplBad ? "Must start with https:// or http://" : undefined}>{(i) =>
                <Input id={i} className="font-mono" disabled={!edit} value={hd.url_template} onChange={(e) => setHd({ ...hd, url_template: e.target.value })} />}</Field>
              <div className="rounded border border-border bg-muted/40 p-2.5">
                <Field label="Live preview — try a ticket number">{(i) => <Input id={i} className="font-mono w-56" value={sample} onChange={(e) => setSample(e.target.value)} />}</Field>
                <div className="mt-2 text-xs space-y-1" aria-live="polite">
                  <div>{reErr ? <OpStatus status="error" label="Format expression is invalid" /> : matches ? <OpStatus status="ok" label="Accepted by the format" /> : <OpStatus status="warning" label="Would be rejected by the format" />}</div>
                  <div className="text-fg-muted">Link: {hd.url_template && !tplBad ? <code className="font-mono break-all text-fg">{hd.url_template.replace("{number}", sample.trim())}</code> : "none (engineers can still paste a URL per ticket)"}</div>
                </div>
              </div>
              {edit && <div className="flex justify-end"><Button variant="primary" loading={act.busy} disabled={!!reErr || tplBad} onClick={() => put("helpdesk", { number_pattern: hd.number_pattern || DEFAULT_PATTERN, url_template: hd.url_template }, "Helpdesk settings saved")}>Save</Button></div>}
            </div>
          </Card>
          <div className="space-y-3">
            <Card>
              <CardHeader title="Asset correlation" description="A rule links records automatically only when its confidence reaches this threshold; below it, the match is suggested to an engineer instead." />
              <div className="p-3.5 space-y-3">
                <Field label={`Auto-link confidence threshold: ${isNaN(t) ? "—" : t.toFixed(2)}`} hint="0.50 – 0.99. Higher is more cautious. Applies to matches made from now on; existing links are unchanged.">{(i) =>
                  <input id={i} type="range" min={0.5} max={0.99} step={0.01} disabled={!edit} className="w-full accent-[hsl(var(--accent))]" value={thr} onChange={(e) => setThr(e.target.value)} />}</Field>
                {edit && <div className="flex justify-end"><Button variant="primary" loading={act.busy} onClick={() => put("correlation", { auto_link_threshold: t }, "Correlation threshold saved")}>Save</Button></div>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Daily review reminder" description={`If the daily review has not been signed off by this hour (${meta.data?.timezone ?? "operational timezone"}), the “Daily review not completed” notification event fires.`} />
              <div className="p-3.5 space-y-3">
                <Field label="Reminder hour (0–23)" error={!(Number.isInteger(h) && h >= 0 && h <= 23) ? "Enter a whole hour between 0 and 23" : undefined}>{(i) => <Input id={i} type="number" min={0} max={23} className="w-28" disabled={!edit} value={hour} onChange={(e) => setHour(e.target.value)} />}</Field>
                {edit && <div className="flex justify-end"><Button variant="primary" loading={act.busy} disabled={!(Number.isInteger(h) && h >= 0 && h <= 23)} onClick={() => put("daily_review", { reminder_hour: h }, "Reminder hour saved")}>Save</Button></div>}
              </div>
            </Card>
            <Card>
              <CardHeader title="VDI desktops (name-identified devices)"
                description="For machines that are re-provisioned so often that every identifier changes while the computer name stays the same. A device whose name starts with one of these prefixes is identified by its name: a rebuilt desktop stays the same asset instead of appearing as a new one, and existing duplicates are folded together within a few minutes of saving." />
              <div className="p-3.5 space-y-3">
                <Field label="Computer-name prefixes" hint="One per line, not case-sensitive, at least 2 characters. Example: VDI- matches VDI-0001, vdi-0002.corp.example…" error={shortPrefix ? `"${shortPrefix}" is too short and would match too many devices` : undefined}>{(i) =>
                  <textarea id={i} rows={4} disabled={!edit} spellCheck={false} className="w-full rounded border border-border bg-bg px-2.5 py-1.5 font-mono text-sm disabled:opacity-60"
                    value={vdiPrefixes} onChange={(e) => setVdiPrefixes(e.target.value)} placeholder={"VDI-\nW11VD"} />}</Field>
                <Field label="Delete old incarnations after (days)" hint="When a desktop is rebuilt, the record of its previous build is removed after this many days. 0 keeps them for the normal retention period.">{(i) =>
                  <Input id={i} type="number" min={0} max={3650} className="w-28" disabled={!edit} value={vdiDays} onChange={(e) => setVdiDays(e.target.value)} />}</Field>
                <ul className="list-disc pl-5 text-xs text-fg-muted space-y-1">
                  <li>If a platform still lists a desktop’s previous build alongside the current one, only the one most recently in contact is collected.</li>
                  <li>These desktops are left out of the “missing from NinjaOne” checks, because they are not managed there.</li>
                  <li>They are also left out of every Trend Vision One check: the “without Trend Vision One” coverage checks, and Trend’s own agent checks if an agent does report in.</li>
                  <li>Their assets are given the group label <span className="font-medium text-fg">VDI</span>, which can be used to filter the inventory and to scope check policies.</li>
                </ul>
                {edit && <div className="flex justify-end"><Button variant="primary" loading={act.busy} disabled={!vdiValid}
                  onClick={() => put("vdi", { name_prefixes: prefixList, purge_superseded_after_days: vd }, prefixList.length ? `Saved. ${prefixList.length} prefix${prefixList.length === 1 ? "" : "es"} apply from the next collection; existing duplicates are folded together within about five minutes.` : "VDI prefixes cleared")}>Save</Button></div>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Endpoint protection: update allowances"
                description="How long a Trend agent, or the spyware / grayware pattern, may be out of date before it is reported, set separately for servers and workstations. A device is only reported if it has also been online (in Trend or NinjaOne) recently enough to have updated. Used by the Endpoint Protection screens and by the agent check and the spyware / grayware check." />
              <div className="p-3.5 space-y-3">
                <div className="grid gap-3 sm:grid-cols-2">
                  {(["server", "workstation"] as const).map((c) => (
                    <div key={c} className="rounded border border-border p-3 space-y-3">
                      <div className="text-sm font-medium">{c === "server" ? "Servers" : "Workstations"}</div>
                      <Field label="Agent out of date for more than (days)" hint="0 reports it as soon as it is seen out of date." error={curBad(cur[`${c}_agent`], 365) ? "Whole number, 0 to 365" : undefined}>{(i) =>
                        <Input id={i} type="number" min={0} max={365} className="w-28" disabled={!edit} value={cur[`${c}_agent`]} onChange={(e) => setCur({ ...cur, [`${c}_agent`]: e.target.value })} />}</Field>
                      <Field label="Spyware / grayware pattern behind for more than (hours)" hint="48 = two days. Counted from when S.A.M. first read the device as not being on the newest version." error={curBad(cur[`${c}_comp`], 8760) ? "Whole number, 0 to 8760" : undefined}>{(i) =>
                        <Input id={i} type="number" min={0} max={8760} className="w-28" disabled={!edit} value={cur[`${c}_comp`]} onChange={(e) => setCur({ ...cur, [`${c}_comp`]: e.target.value })} />}</Field>
                      <Field label="Agent: counts as online if seen within (days)" hint="A device not seen by Trend or NinjaOne within this many days is treated as offline for the agent: it could not have updated, so it is not reported. Used by “Hide devices not online” on the agent tabs." error={curBad(cur[`${c}_online`], 365) || Number(cur[`${c}_online`]) < 1 ? "Whole number, 1 to 365" : undefined}>{(i) =>
                        <Input id={i} type="number" min={1} max={365} className="w-28" disabled={!edit} value={cur[`${c}_online`]} onChange={(e) => setCur({ ...cur, [`${c}_online`]: e.target.value })} />}</Field>
                      <Field label="Spyware / grayware: counts as online if seen within (days)" hint="The same, for the spyware / grayware pattern. Used by “Hide devices not online” on the component tabs." error={curBad(cur[`${c}_conline`], 365) || Number(cur[`${c}_conline`]) < 1 ? "Whole number, 1 to 365" : undefined}>{(i) =>
                        <Input id={i} type="number" min={1} max={365} className="w-28" disabled={!edit} value={cur[`${c}_conline`]} onChange={(e) => setCur({ ...cur, [`${c}_conline`]: e.target.value })} />}</Field>
                      <Field label="Agent releases behind allowed (N-x)" hint="Trend releases the agent monthly (202610, 202611, …). 2 = an agent may be up to two releases behind the latest before the device is highlighted. An agent Trend reports as out of date that is further behind than this is reported straight away, without the time allowance." error={curBad(cur[`${c}_aver`], 24) ? "Whole number, 0 to 24" : undefined}>{(i) =>
                        <Input id={i} type="number" min={0} max={24} className="w-28" disabled={!edit} value={cur[`${c}_aver`]} onChange={(e) => setCur({ ...cur, [`${c}_aver`]: e.target.value })} />}</Field>
                      <Field label="Spyware / grayware versions behind allowed (N-x)" hint="2 = the pattern may be up to two versions behind the latest (N-2). A device further behind than this is out of date, and is reported once it has been so for longer than the hours above. 0 = must be on the latest." error={curBad(cur[`${c}_ver`], 50) ? "Whole number, 0 to 50" : undefined}>{(i) =>
                        <Input id={i} type="number" min={0} max={50} className="w-28" disabled={!edit} value={cur[`${c}_ver`]} onChange={(e) => setCur({ ...cur, [`${c}_ver`]: e.target.value })} />}</Field>
                    </div>
                  ))}
                </div>
                <p className="text-xs text-fg-muted">Changes apply to the screens immediately and to issues at the next check evaluation (within a few minutes). Devices Trend has not classed as server or workstation use the workstation allowance.</p>
                {edit && <div className="flex justify-end"><Button variant="primary" loading={act.busy} disabled={curBad(cur.server_agent, 365) || curBad(cur.workstation_agent, 365) || curBad(cur.server_comp, 8760) || curBad(cur.workstation_comp, 8760) || curBad(cur.server_ver, 50) || curBad(cur.workstation_ver, 50) || curBad(cur.server_aver, 24) || curBad(cur.workstation_aver, 24) || curBad(cur.server_online, 365) || curBad(cur.workstation_online, 365) || Number(cur.server_online) < 1 || Number(cur.workstation_online) < 1 || curBad(cur.server_conline, 365) || curBad(cur.workstation_conline, 365) || Number(cur.server_conline) < 1 || Number(cur.workstation_conline) < 1}
                  onClick={() => put("trend_currency", { server: { agent_days: Number(cur.server_agent), component_hours: Number(cur.server_comp), component_versions_behind: Number(cur.server_ver), agent_versions_behind: Number(cur.server_aver), agent_online_days: Number(cur.server_online), component_online_days: Number(cur.server_conline) }, workstation: { agent_days: Number(cur.workstation_agent), component_hours: Number(cur.workstation_comp), component_versions_behind: Number(cur.workstation_ver), agent_versions_behind: Number(cur.workstation_aver), agent_online_days: Number(cur.workstation_online), component_online_days: Number(cur.workstation_conline) } }, "Update allowances saved")}>Save</Button></div>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Endpoint protection: latest versions"
                description="Trend does not publish a “latest version”, so S.A.M. works it out. For the agent it is the version run by the devices Trend itself reports as up to date. For the spyware / grayware pattern it is the newest version seen on any device. The Endpoint Protection screens show each device’s installed version next to it. Enter a version here only to override what was worked out - for example to hold the latest at a version you have approved." />
              <div className="p-3.5 space-y-3">
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Latest agent version – servers" hint={`Worked out: ${comps.data?.agent?.server?.derived ?? "not known yet"}`}>{(i) => <Input id={i} disabled={!edit} placeholder={comps.data?.agent?.server?.derived ?? ""} value={refAgent.server} onChange={(e) => setRefAgent({ ...refAgent, server: e.target.value })} />}</Field>
                  <Field label="Latest agent version – workstations" hint={`Worked out: ${comps.data?.agent?.workstation?.derived ?? "not known yet"}`}>{(i) => <Input id={i} disabled={!edit} placeholder={comps.data?.agent?.workstation?.derived ?? ""} value={refAgent.workstation} onChange={(e) => setRefAgent({ ...refAgent, workstation: e.target.value })} />}</Field>
                </div>
                <div>
                  <div className="mb-1 text-sm font-medium">Monitored components</div>
                  <p className="mb-1.5 text-xs text-fg-muted">
                    {(comps.data?.monitored ?? []).length
                      ? <>Only the patterns and engines whose name contains <span className="font-medium text-fg">{(comps.data.monitored as string[]).join(", ")}</span> are collected and monitored; no other component is stored or can raise an issue.</>
                      : <>Every pattern and engine is collected and monitored.</>}
                    {" "}This is the “monitored components” setting on the Trend integration (Administration → Integrations).
                  </p>
                  {comps.isLoading ? <p className="text-xs text-fg-muted">Loading…</p> : !(comps.data?.items ?? []).length
                    ? <p className="text-xs text-fg-muted">No monitored component has been collected yet. Versions are read from Trend every few hours (“Component versions” on the Trend integration) for devices that connected in the last 14 days. If that collection has run and this is still empty, the “monitored components” setting matches nothing Trend calls its components - the collection run says so.</p>
                    : (
                      <div className="max-h-96 overflow-auto rounded border border-border">
                        <table className="w-full text-sm">
                          <thead className="sticky top-0 bg-surface"><tr className="border-b border-border text-left text-xs text-fg-muted">
                            <th scope="col" className="px-3 py-1.5 font-medium">Component</th><th scope="col" className="px-3 py-1.5 text-right font-medium">Devices</th>
                            <th scope="col" className="px-3 py-1.5 font-medium">Latest (newest seen)</th><th scope="col" className="px-3 py-1.5 text-right font-medium">Devices not on latest</th><th scope="col" className="px-3 py-1.5 font-medium">Override</th>
                          </tr></thead>
                          <tbody>
                            {(comps.data.items as any[]).map((c) => (
                              <tr key={c.name} className="border-b border-border/60 last:border-b-0">
                                <td className="px-3 py-1">{c.name}{c.kind && <span className="ml-1.5 text-2xs text-fg-subtle">{c.kind}</span>}</td>
                                <td className="px-3 py-1 text-right tabular">{c.devices}</td>
                                <td className="px-3 py-1 tabular">{c.latest_seen ?? <span className="text-fg-subtle" title="No device has reported a version for this component.">not known</span>}</td>
                                <td className="px-3 py-1 text-right tabular">{c.behind ?? "—"}</td>
                                <td className="px-3 py-1"><Input aria-label={`Latest version of ${c.name}`} className="h-7 w-40" disabled={!edit} placeholder={c.latest_seen ?? ""} value={refComp[c.name] ?? ""} onChange={(e) => setRefComp({ ...refComp, [c.name]: e.target.value })} /></td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>)}
                  <p className="mt-1.5 text-xs text-fg-muted">“Devices not on latest” counts devices on any older version, before the N-x allowance above is applied. An override takes part in the check exactly as the worked-out version does.</p>
                </div>
                {edit && <div className="flex justify-end"><Button variant="primary" loading={act.busy}
                  onClick={() => act.run(() => api.put("/settings/trend_reference_versions", { value: { agent: refAgent, components: refComp } }), "Latest versions saved", ["/settings", "/security/trend-components"])}>Save</Button></div>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Deployment" />
              <dl className="p-3.5 text-sm grid grid-cols-[160px_1fr] gap-y-1.5"><dt className="text-fg-muted">Application version</dt><dd>{meta.data?.version ?? "—"}</dd><dt className="text-fg-muted">Operational timezone</dt><dd>{meta.data?.timezone ?? "—"}</dd></dl>
            </Card>
          </div>
        </div>
      )}</QueryBody>
    </>
  );
}
