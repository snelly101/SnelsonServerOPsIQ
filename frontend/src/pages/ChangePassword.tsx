import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Logo } from "@/components/shell/Logo";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input } from "@/components/ui/input";
import { ErrorNote } from "@/components/ui/misc";
import { api, setCsrfToken } from "@/lib/api";
import { useAuthConfig } from "@/lib/auth";

/** Shared form. Local accounts only; Entra users change their password in Entra. */
function useChangePassword(onDone: () => void) {
  const qc = useQueryClient();
  const cfg = useAuthConfig();
  const min = cfg.data?.min_password_length ?? 12;
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<Error | null>(null);
  const [busy, setBusy] = useState(false);
  const mismatch = confirm.length > 0 && next !== confirm;
  const valid = current.length > 0 && next.length >= min && next === confirm;
  const submit = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!valid) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.post<{ csrf_token: string }>("/auth/change-password", { current_password: current, new_password: next });
      setCsrfToken(r.csrf_token);
      await qc.invalidateQueries({ queryKey: ["me"] });
      onDone();
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  };
  const fields = (currentLabel: string) => (
    <div className="space-y-3">
      <Field label={currentLabel} required>{(id) => <Input id={id} type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />}</Field>
      <Field label="New password" required hint={`At least ${min} characters. A long passphrase is best.`}>{(id) => <Input id={id} type="password" autoComplete="new-password" required minLength={min} value={next} onChange={(e) => setNext(e.target.value)} />}</Field>
      <Field label="Confirm new password" required error={mismatch ? "The passwords do not match" : undefined}>{(id) => <Input id={id} type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={mismatch} />}</Field>
      <ErrorNote error={error} />
    </div>
  );
  return { fields, submit, busy, valid };
}

/** Full-screen step shown when a temporary password must be replaced before anything else. */
export function ForcedPasswordChange({ email, onSignOut }: { email: string; onSignOut: () => void }) {
  const f = useChangePassword(() => undefined);
  return (
    <div className="min-h-screen flex items-center justify-center p-6">
      <form onSubmit={f.submit} className="w-full max-w-sm">
        <div className="mb-6 rounded-md bg-sidebar p-4"><Logo /></div>
        <h1 className="text-lg font-semibold">Choose a new password</h1>
        <p className="mt-1 mb-4 text-sm text-fg-muted">You signed in as <span className="font-medium text-fg">{email}</span> with a temporary password. Replace it to continue.</p>
        {f.fields("Temporary password")}
        <Button type="submit" variant="primary" loading={f.busy} disabled={!f.valid} className="mt-4 w-full justify-center">Set password and continue</Button>
        <button type="button" onClick={onSignOut} className="mt-3 w-full text-center text-xs text-fg-muted hover:underline">Sign out</button>
      </form>
    </div>
  );
}

export function ChangePasswordDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const f = useChangePassword(() => onOpenChange(false));
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Change password"
      footer={<><Button onClick={() => onOpenChange(false)}>Cancel</Button><Button variant="primary" loading={f.busy} disabled={!f.valid} onClick={() => void f.submit()}>Change password</Button></>}>
      <form onSubmit={f.submit}>
        <p className="mb-3 text-sm text-fg-muted">Changing your password signs out your other sessions.</p>
        {f.fields("Current password")}
        <button type="submit" className="hidden" aria-hidden tabIndex={-1} />
      </form>
    </Dialog>
  );
}
