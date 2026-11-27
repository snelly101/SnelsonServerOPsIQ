import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Logo } from "@/components/shell/Logo";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/input";
import { ErrorNote } from "@/components/ui/misc";
import { api, setCsrfToken } from "@/lib/api";
import { useAuthConfig } from "@/lib/auth";

const ROLES = ["administrator", "it_manager", "engineer", "auditor", "viewer"];

export function Login() {
  const cfg = useAuthConfig();
  const qc = useQueryClient();
  const [email, setEmail] = useState("engineer@example.test");
  const [role, setRole] = useState("administrator");
  const [error, setError] = useState<Error | null>(null);
  const [busy, setBusy] = useState(false);
  const [localEmail, setLocalEmail] = useState("");
  const [localPassword, setLocalPassword] = useState("");
  const [localError, setLocalError] = useState<Error | null>(null);
  const [localBusy, setLocalBusy] = useState(false);

  const localLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalBusy(true);
    setLocalError(null);
    try {
      const r = await api.post<{ csrf_token: string }>("/auth/local-login", { email: localEmail, password: localPassword });
      setCsrfToken(r.csrf_token);
      setLocalPassword("");
      await qc.invalidateQueries({ queryKey: ["me"] });
    } catch (err) {
      const status = (err as { status?: number }).status;
      setLocalError(status === 401 ? new Error("Invalid e-mail address or password, or the account is temporarily locked.")
        : status === 429 ? new Error("Too many attempts. Wait a minute and try again.") : (err as Error));
    } finally {
      setLocalBusy(false);
    }
  };
  const params = new URLSearchParams(window.location.search);
  const next = window.location.pathname === "/login" ? "/" : window.location.pathname + window.location.search;

  const devLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.post<{ csrf_token: string }>("/auth/dev-login", { email, role });
      setCsrfToken(r.csrf_token);
      await qc.invalidateQueries({ queryKey: ["me"] });
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen grid lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
      <div className="hidden lg:flex flex-col justify-between bg-sidebar p-10 text-sidebar-fg">
        <Logo />
        <div>
          <p className="text-2xl font-semibold text-white tracking-tight leading-snug max-w-md">Intelligent IT Operations.<br />Complete Infrastructure Assurance.</p>
          <p className="mt-3 text-sm text-sidebar-muted max-w-md">One place for daily infrastructure, security, backup and endpoint checks — with evidence that the data behind every result is complete.</p>
        </div>
        <p className="text-2xs text-sidebar-muted">{cfg.data ? `Version ${cfg.data.version}` : ""}</p>
      </div>
      <main className="flex items-center justify-center p-6">
        <div className="w-full max-w-sm">
          <div className="lg:hidden mb-8 rounded-md bg-sidebar p-4"><Logo /></div>
          <h1 className="text-lg font-semibold">Sign in</h1>
          <p className="mt-1 text-sm text-fg-muted">{cfg.data?.sso_enabled || !cfg.data?.local_auth_enabled
            ? "Access is restricted to your organisation's Microsoft Entra ID tenant."
            : "Sign in with your OpsIQ account."}</p>
          {params.get("error") && <p role="alert" className="mt-3 rounded border border-warn/30 bg-warn-soft px-2.5 py-1.5 text-xs text-warn">Sign-in was cancelled or could not be completed. Please try again.</p>}
          {cfg.isError && <ErrorNote className="mt-3" error={new Error("Cannot reach the OpsIQ server.")} />}
          <div className="mt-5">
            {cfg.data?.sso_enabled ? (
              <a href={`/api/auth/login?next=${encodeURIComponent(next)}`}
                className="flex h-9 w-full items-center justify-center gap-2.5 rounded bg-accent text-accent-fg text-sm font-medium hover:bg-accent/90">
                <svg viewBox="0 0 21 21" className="size-4" aria-hidden><path fill="#f25022" d="M1 1h9v9H1z" /><path fill="#7fba00" d="M11 1h9v9h-9z" /><path fill="#00a4ef" d="M1 11h9v9H1z" /><path fill="#ffb900" d="M11 11h9v9h-9z" /></svg>
                Sign in with Microsoft
              </a>
            ) : cfg.data && !cfg.data.local_auth_enabled ? (
              <p className="rounded border border-border bg-muted/50 px-3 py-2 text-xs text-fg-muted">Microsoft Entra ID sign-in has not been configured on this server. See the Entra application registration guide.</p>
            ) : null}
          </div>
          {cfg.data?.local_auth_enabled && (
            <form onSubmit={localLogin} className={cfg.data.sso_enabled ? "mt-6 border-t border-border pt-5 space-y-3" : "space-y-3"}>
              {cfg.data.sso_enabled && <p className="text-xs font-medium text-fg-muted">Or use a local OpsIQ account</p>}
              <Field label="E-mail address">{(id) => <Input id={id} type="email" autoComplete="username" required value={localEmail} onChange={(e) => setLocalEmail(e.target.value)} />}</Field>
              <Field label="Password">{(id) => <Input id={id} type="password" autoComplete="current-password" required value={localPassword} onChange={(e) => setLocalPassword(e.target.value)} />}</Field>
              <ErrorNote error={localError} />
              <Button type="submit" variant={cfg.data.sso_enabled ? "outline" : "primary"} loading={localBusy} className="w-full justify-center">Sign in</Button>
              <p className="text-2xs text-fg-subtle">Forgotten password or locked out? Ask an OpsIQ administrator to reset it.</p>
            </form>
          )}
          {cfg.data?.dev_auth_enabled && (
            <form onSubmit={devLogin} className="mt-6 rounded-md border border-dashed border-warn/50 p-3 space-y-3">
              <p className="text-xs font-medium text-warn">Development sign-in (disabled in production)</p>
              <Field label="Email">{(id) => <Input id={id} type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
              <Field label="Role">{(id) => <Select id={id} value={role} onChange={(e) => setRole(e.target.value)}>{ROLES.map((r) => <option key={r}>{r}</option>)}</Select>}</Field>
              <ErrorNote error={error} />
              <Button type="submit" variant="outline" loading={busy} className="w-full justify-center">Sign in (development)</Button>
            </form>
          )}
        </div>
      </main>
    </div>
  );
}
