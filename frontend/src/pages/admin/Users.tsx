import { useQuery } from "@tanstack/react-query";
import { Check, Minus, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { Badge, Card, CardHeader, PageHeader, RelativeTime } from "@/components/ui/misc";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { useAuth, useAuthConfig } from "@/lib/auth";
import { ConfirmDialog, OpStatus, QueryBody, SimpleTable, useAct } from "./shared";

export const ROLE_LABELS: Record<string, string> = { administrator: "Administrator", it_manager: "IT Manager", engineer: "Engineer", auditor: "Auditor", viewer: "Viewer" };
const ROLE_DESC: Record<string, string> = {
  administrator: "Full application administration: integrations, credentials, policies, settings and user management.",
  it_manager: "Operational oversight: reports, issue assignment, daily review and approved policy management.",
  engineer: "Investigates issues, assigns them, records helpdesk tickets and notes, correlates assets and completes daily reviews.",
  auditor: "Read-only access to historical checks, assurance evidence, reports and audit records.",
  viewer: "Read-only access to dashboards and operational information.",
};
// Mirrors backend/app/core/security.py (PERMISSIONS). The backend is authoritative and enforces every request.
const PERMS: [string, string, string[]][] = [
  ["read", "View dashboards, checks, issues, assets and reports", ["administrator", "it_manager", "engineer", "auditor", "viewer"]],
  ["audit.read", "View audit history and verify its integrity", ["administrator", "it_manager", "auditor"]],
  ["issues.write", "Acknowledge, assign, note, link tickets, accept risk", ["administrator", "it_manager", "engineer"]],
  ["reviews.write", "Start and sign off the daily review", ["administrator", "it_manager", "engineer"]],
  ["assets.correlate", "Confirm, reject, merge, split and link asset records", ["administrator", "it_manager", "engineer"]],
  ["collect.trigger", "Trigger an immediate collection", ["administrator", "it_manager", "engineer"]],
  ["policies.write", "Edit checks, thresholds, exclusions and maintenance windows", ["administrator", "it_manager"]],
  ["reports.manage", "Generate reports, manage schedules, record corrections", ["administrator", "it_manager"]],
  ["notifications.write", "Manage notification channels and rules", ["administrator", "it_manager"]],
  ["correlation.rules", "Edit asset matching rules and attribute precedence", ["administrator", "it_manager"]],
  ["integrations.write", "Create and configure integrations, rotate credentials", ["administrator"]],
  ["users.write", "Manage users and role mappings", ["administrator"]],
  ["settings.write", "Change system settings", ["administrator"]],
  ["retention.write", "Change data retention policies", ["administrator"]],
];
const ROLES = Object.keys(ROLE_LABELS);

/** Where a signed-in user's role comes from when no administrator has set it by hand. */
export function roleSource(authSource: string): { label: string; follow: string; released: string } {
  return authSource === "ad"
    ? { label: "Active Directory groups (updated at sign-in)", follow: "Follow AD groups", released: "Override released — the role follows the Active Directory groups from the next sign-in" }
    : { label: "Entra ID (updated at sign-in)", follow: "Follow Entra", released: "Override released — the role follows Entra from the next sign-in" };
}

/** The line under "Users & Roles": how people sign in to this server, and where their role comes from. */
export function usersIntro(localOn: boolean, adOn: boolean): string {
  const ad = adOn ? " Active Directory sign-in is enabled (OPSIQ_AD_AUTH_ENABLED): only members of a mapped Active Directory group can sign in, with the role of the highest group they are in." : "";
  return localOn
    ? `Local S.A.M. accounts are enabled on this server (OPSIQ_LOCAL_AUTH_ENABLED). Entra ID users get their role from app roles or mapped security groups at each sign-in; local accounts have the role set here.${ad}`
    : adOn
    ? `Local passwords are disabled on this server.${ad} Entra ID users get their role from app roles or mapped security groups at each sign-in. A manual override pins a user's role until it is released.`
    : "Sign-in is through Microsoft Entra ID only; local passwords are disabled on this server. Roles normally come from Entra app roles or mapped security groups at each sign-in. A manual override pins a user's role until it is released.";
}

export const CLAIM_TYPES: Record<string, { option: string; column: string; field: string; hint?: string }> = {
  group: { option: "Entra security group (object ID)", column: "Security group (object ID)", field: "Group object ID" },
  app_role: { option: "App role value", column: "App role value", field: "App role value" },
  ad_group: { option: "Active Directory group", column: "Active Directory group", field: "Group name or distinguished name",
    hint: "The group's name (SAM-Administrators) or its full distinguished name (CN=SAM-Administrators,OU=Groups,DC=corp,DC=example). Members of groups inside it count too. A name that matches more than one group grants nothing." },
};

export function Users() {
  const { me } = useAuth();
  const users = useQuery<any[]>({ queryKey: ["/users"], queryFn: () => api.get("/users") });
  const maps = useQuery<any[]>({ queryKey: ["/role-mappings"], queryFn: () => api.get("/role-mappings") });
  const act = useAct();
  const [add, setAdd] = useState<any>(null);
  const [del, setDel] = useState<any>(null);
  const [deact, setDeact] = useState<any>(null);
  const cfg = useAuthConfig();
  const localOn = !!cfg.data?.local_auth_enabled;
  const adOn = !!cfg.data?.ad_auth_enabled;
  const [newLocal, setNewLocal] = useState<any>(null);
  const [reset, setReset] = useState<any>(null);
  const [issued, setIssued] = useState<{ email: string; password: string } | null>(null);
  const issue = async (fn: () => Promise<any>, email: string, msg: string) => {
    const res = await act.run(fn, msg, ["/users"]);
    if (res?.temporary_password) setIssued({ email, password: res.temporary_password });
    return !!res;
  };
  const patch = (u: any, body: any, msg: string) => act.run(() => api.patch(`/users/${u.id}`, body), msg, ["/users"]);
  return (
    <>
      <PageHeader title="Users & Roles"
        description={usersIntro(localOn, adOn)}
        actions={localOn ? <Button onClick={() => setNewLocal({ email: "", display_name: "", role: "engineer" })}><Plus />Add local account</Button> : undefined} />
      <Tabs defaultValue="users">
        <TabsList><TabsTrigger value="users">Users</TabsTrigger><TabsTrigger value="mappings">Role mappings</TabsTrigger><TabsTrigger value="roles">Roles and permissions</TabsTrigger></TabsList>
        <TabsContent value="users">
          <Card>
            <QueryBody q={users}>{() => (
              <SimpleTable<any> rows={users.data!} rowKey={(u) => u.id} empty="No users have signed in yet."
                cols={[
                  { header: "User", cell: (u) => <><span className="font-medium">{u.display_name}</span>{u.id === me.id && <Badge className="ml-1.5">you</Badge>}<span className="block text-xs text-fg-muted">{u.email}</span></> },
                  { header: "Role", cell: (u) => (
                    <Select aria-label={`Role for ${u.display_name}`} className="h-7 w-40 text-xs" value={u.role} disabled={act.busy || u.id === me.id} title={u.id === me.id ? "You cannot change your own role" : undefined}
                      onChange={(e) => patch(u, { role: e.target.value, role_source: "override" }, `${u.display_name} is now ${ROLE_LABELS[e.target.value]} (manual override, audited)`)}>
                      {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}
                    </Select>) },
                  { header: "Role source", cell: (u) => u.auth_source === "local"
                    ? <span className="inline-flex items-center gap-1.5"><Badge>local account</Badge>{u.locked && <Badge tone="outline" className="border-warn/40 text-warn">locked</Badge>}{u.must_change_password && <span className="text-xs text-fg-muted">temporary password</span>}</span>
                    : u.role_source === "override"
                    ? <span className="inline-flex items-center gap-2"><Badge tone="accent">manual override</Badge><button type="button" className="text-xs text-accent hover:underline disabled:opacity-50" disabled={act.busy} onClick={() => patch(u, { role_source: "entra" }, roleSource(u.auth_source).released)}>{roleSource(u.auth_source).follow}</button></span>
                    : <span className="text-xs text-fg-muted">{roleSource(u.auth_source).label}</span> },
                  { header: "Last sign-in", cell: (u) => <RelativeTime value={u.last_login_at} /> },
                  { header: "Status", cell: (u) => u.is_active ? <OpStatus status="ok" label="Active" /> : <OpStatus status="unknown" label="Deactivated" /> },
                  { header: "", align: "right", cell: (u) => u.id !== me.id && (
                    <span className="inline-flex gap-1.5">
                      {localOn && u.auth_source === "local" && u.is_active && <Button size="sm" onClick={() => setReset(u)}>Reset password</Button>}
                      {u.is_active
                        ? <Button size="sm" onClick={() => setDeact(u)}>Deactivate</Button>
                        : <Button size="sm" disabled={act.busy} onClick={() => patch(u, { is_active: true }, `${u.display_name} reactivated`)}>Reactivate</Button>}
                    </span>) },
                ]} />
            )}</QueryBody>
          </Card>
        </TabsContent>
        <TabsContent value="mappings">
          <Card>
            <CardHeader title="Groups and app roles → S.A.M. roles" description={"Entra app roles named exactly administrator, it_manager, engineer, auditor or viewer need no mapping. When a user matches several, the highest role applies. Entra users matching none are denied unless a default role is configured on the server."
              + (adOn ? " With Active Directory sign-in, only members of a mapped Active Directory group can sign in at all." : "")}
              actions={<Button size="sm" onClick={() => setAdd({ claim_type: "group", claim_value: "", role: "engineer", description: "" })}><Plus />Add mapping</Button>} />
            <QueryBody q={maps}>{() => (
              <SimpleTable<any> rows={maps.data!} rowKey={(m) => m.id} empty="No mappings are defined here. Mappings from the server's environment configuration (OPSIQ_ENTRA_ROLE_MAP, OPSIQ_AD_ROLE_MAP), if any, still apply and are not listed."
                cols={[
                  { header: "Claim", cell: (m) => CLAIM_TYPES[m.claim_type]?.column ?? m.claim_type },
                  { header: "Value", cell: (m) => <code className="font-mono text-xs break-all">{m.claim_value}</code> },
                  { header: "Grants role", cell: (m) => <Badge tone="accent">{ROLE_LABELS[m.role] ?? m.role}</Badge> },
                  { header: "Description", cell: (m) => m.description || <span className="text-fg-subtle">—</span> },
                  { header: "", align: "right", cell: (m) => <Button size="icon" variant="ghost" aria-label="Delete mapping" onClick={() => setDel(m)}><Trash2 /></Button> },
                ]} />
            )}</QueryBody>
          </Card>
          <p className="mt-2 text-xs text-fg-muted">Users in very many groups may receive no group list in their sign-in token (Entra “groups overage”). Prefer app roles, or configure the app registration to emit only groups assigned to the application.</p>
        </TabsContent>
        <TabsContent value="roles">
          <Card>
            <CardHeader title="What each role can do" description="Authorisation is enforced by the backend on every request; hiding a menu item is never the control." />
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="border-b text-left"><th className="label px-3 py-1.5 font-medium">Permission</th>{ROLES.map((r) => <th key={r} className="label px-3 py-1.5 font-medium text-center whitespace-nowrap">{ROLE_LABELS[r]}</th>)}</tr></thead>
                <tbody>
                  {PERMS.map(([p, desc, roles]) => (
                    <tr key={p} className="border-b last:border-b-0">
                      <td className="px-3 py-1.5">{desc}<code className="ml-2 font-mono text-2xs text-fg-subtle">{p}</code></td>
                      {ROLES.map((r) => <td key={r} className="px-3 py-1.5 text-center">{roles.includes(r) ? <><Check className="inline size-4 text-ok" aria-hidden /><span className="sr-only">Allowed</span></> : <><Minus className="inline size-4 text-fg-subtle" aria-hidden /><span className="sr-only">Not allowed</span></>}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <dl className="border-t p-3.5 space-y-1.5 text-sm">{ROLES.map((r) => <div key={r} className="flex gap-3"><dt className="w-32 shrink-0 font-medium">{ROLE_LABELS[r]}</dt><dd className="text-fg-muted">{ROLE_DESC[r]}</dd></div>)}
              <p className="pt-1 text-xs text-fg-subtle">Administrative resolution of an issue additionally requires the IT Manager or Administrator role.</p></dl>
          </Card>
        </TabsContent>
      </Tabs>
      {add && (
        <Dialog open onOpenChange={() => setAdd(null)} title="Add role mapping"
          footer={<><Button onClick={() => setAdd(null)}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!add.claim_value.trim()} onClick={async () => { const ok = await act.run(() => api.post("/role-mappings", { ...add, claim_value: add.claim_value.trim() }), "Mapping added (audited). It applies at each user's next sign-in.", ["/role-mappings"]); if (ok) setAdd(null); }}>Add</Button></>}>
          <div className="space-y-3">
            <Field label="Claim type" required>{(i) => <Select id={i} value={add.claim_type} onChange={(e) => setAdd({ ...add, claim_type: e.target.value })}>{Object.entries(CLAIM_TYPES).filter(([k]) => k !== "ad_group" || adOn).map(([k, c]) => <option key={k} value={k}>{c.option}</option>)}</Select>}</Field>
            <Field label={CLAIM_TYPES[add.claim_type].field} hint={CLAIM_TYPES[add.claim_type].hint} required>{(i) => <Input id={i} className="font-mono" maxLength={512} value={add.claim_value} onChange={(e) => setAdd({ ...add, claim_value: e.target.value })} />}</Field>
            <Field label="S.A.M. role" required>{(i) => <Select id={i} value={add.role} onChange={(e) => setAdd({ ...add, role: e.target.value })}>{ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</Select>}</Field>
            <Field label="Description">{(i) => <Input id={i} value={add.description} onChange={(e) => setAdd({ ...add, description: e.target.value })} />}</Field>
          </div>
        </Dialog>
      )}
      {newLocal && (
        <Dialog open onOpenChange={() => setNewLocal(null)} title="Add local account"
          footer={<><Button onClick={() => setNewLocal(null)}>Cancel</Button><Button variant="primary" loading={act.busy} disabled={!/^[^@\s]+@[^@\s]+$/.test(newLocal.email.trim())}
            onClick={async () => { const ok = await issue(() => api.post("/users", { ...newLocal, email: newLocal.email.trim() }), newLocal.email.trim().toLowerCase(), "Local account created (audited)"); if (ok) setNewLocal(null); }}>Create account</Button></>}>
          <div className="space-y-3">
            <p className="text-sm text-fg-muted">The account gets a one-time password that must be changed at first sign-in. Prefer Entra ID sign-in where possible: local accounts are not covered by your tenant's MFA or Conditional Access.</p>
            <Field label="E-mail address (used as the sign-in name)" required>{(i) => <Input id={i} type="email" value={newLocal.email} onChange={(e) => setNewLocal({ ...newLocal, email: e.target.value })} />}</Field>
            <Field label="Display name">{(i) => <Input id={i} value={newLocal.display_name} onChange={(e) => setNewLocal({ ...newLocal, display_name: e.target.value })} />}</Field>
            <Field label="Role" required>{(i) => <Select id={i} value={newLocal.role} onChange={(e) => setNewLocal({ ...newLocal, role: e.target.value })}>{ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</Select>}</Field>
          </div>
        </Dialog>
      )}
      <ConfirmDialog open={!!reset} onOpenChange={() => setReset(null)} title={`Reset password for ${reset?.display_name}?`} confirmLabel="Reset password" busy={act.busy}
        onConfirm={async () => { await issue(() => api.post(`/users/${reset.id}/reset-password`), reset.email, "Password reset (audited)"); setReset(null); }}>
        <p>A new one-time password is issued, the account is unlocked, and the user's current sessions are ended.</p>
      </ConfirmDialog>
      {issued && (
        <Dialog open onOpenChange={() => setIssued(null)} title="One-time password"
          footer={<><Button onClick={() => void navigator.clipboard?.writeText(issued.password)}>Copy</Button><Button variant="primary" onClick={() => setIssued(null)}>Done</Button></>}>
          <p className="text-sm text-fg-muted">Give this to <span className="font-medium text-fg">{issued.email}</span> through a secure channel. It is shown once, is not stored in readable form, and must be changed at first sign-in.</p>
          <code className="mt-3 block select-all rounded border border-border bg-muted/50 px-3 py-2 font-mono text-sm break-all">{issued.password}</code>
        </Dialog>
      )}
      <ConfirmDialog open={!!del} onOpenChange={() => setDel(null)} title="Delete role mapping?" danger confirmLabel="Delete" busy={act.busy}
        onConfirm={async () => { await act.run(() => api.del(`/role-mappings/${del.id}`), "Mapping deleted", ["/role-mappings"]); setDel(null); }}>
        <p>Users who rely only on this mapping lose their role at their next sign-in.</p>
      </ConfirmDialog>
      <ConfirmDialog open={!!deact} onOpenChange={() => setDeact(null)} title={`Deactivate ${deact?.display_name}?`} danger confirmLabel="Deactivate" busy={act.busy}
        onConfirm={async () => { await patch(deact, { is_active: false }, `${deact.display_name} deactivated`); setDeact(null); }}>
        <p>The user is refused at their next request, even with a valid sign-in. Their history and audit records are kept.</p>
      </ConfirmDialog>
    </>
  );
}
