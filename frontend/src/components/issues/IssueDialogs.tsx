import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { ErrorNote } from "@/components/ui/misc";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { useUsers } from "@/lib/queries";

export type IssueDialogKind = "acknowledge" | "assign" | "ticket" | "accept_risk" | "note" | "resolve" | "suppress" | "exclude";

const TITLES: Record<IssueDialogKind, string> = {
  acknowledge: "Acknowledge", assign: "Assign", ticket: "Record helpdesk ticket", accept_risk: "Accept risk",
  note: "Add note", resolve: "Administrative resolution", suppress: "Temporarily suppress", exclude: "Exclude from this check",
};
const DESCRIPTIONS: Record<IssueDialogKind, string> = {
  acknowledge: "Acknowledging records that an engineer has seen the issue. Its technical severity is unchanged.",
  assign: "Assign responsibility for investigating.",
  ticket: "Reference a ticket already logged in the helpdesk. This does not resolve the issue or change its severity.",
  accept_risk: "The issue stays visible and keeps its severity. When the acceptance expires it returns to the investigation queue.",
  note: "Notes are kept in the issue's activity history.",
  resolve: "An explicit, audited disposition for cases collection cannot verify (e.g. a decommissioned device). If the fault is detected again the issue re-opens as recurring.",
  suppress: "Hides the issue from the active queue until the chosen time. Health and severity are not changed.",
  exclude: "Use when the device is not required to pass this check, for example the agent cannot be installed on it. The device is left out of the check from now on and the issue closes as excluded by policy. The exception is recorded with its reason and owner, listed under Thresholds & Policies, and can be ended at any time.",
};

function localInputValue(d: Date) {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** One dialog for every issue workflow action; works for a single issue or a bulk selection. */
export function IssueActionDialog({ kind, ids, onClose, onDone }: { kind: IssueDialogKind | null; ids: string[]; onClose: () => void; onDone?: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const users = useUsers();
  const [note, setNote] = useState("");
  const [assignee, setAssignee] = useState("");
  const [number, setNumber] = useState("");
  const [url, setUrl] = useState("");
  const [reason, setReason] = useState("");
  const [owner, setOwner] = useState("");
  const [until, setUntil] = useState("");
  useEffect(() => {
    if (kind) {
      setNote(""); setAssignee(""); setNumber(""); setUrl(""); setReason(""); setOwner("");
      setUntil(kind === "exclude" ? "" : localInputValue(new Date(Date.now() + (kind === "suppress" ? 1 : 30) * 86400_000)));
    }
  }, [kind]);

  const m = useMutation({
    mutationFn: (): Promise<any> => {
      if (kind === "exclude") {
        const ownerName = (users.data ?? []).find((u) => u.id === owner)?.display_name ?? "";
        return api.post("/issues/exclude", { ids, reason, owner_name: ownerName, expires_at: until ? new Date(until).toISOString() : null });
      }
      const body: Record<string, unknown> = { action: kind === "suppress" ? "workflow" : kind, note };
      if (kind === "assign") body.assignee_id = assignee || null;
      if (kind === "ticket") Object.assign(body, { ticket_number: number.trim(), ticket_url: url.trim() || null });
      if (kind === "accept_risk") Object.assign(body, { reason, owner_id: owner || null, expires_at: new Date(until).toISOString(), ticket_number: number.trim() || null });
      if (kind === "suppress") Object.assign(body, { workflow_state: "suppressed", suppress_until: new Date(until).toISOString() });
      return ids.length === 1 ? api.post(`/issues/${ids[0]}/actions`, body) : api.post("/issues/bulk", { ...body, ids });
    },
    onSuccess: (r: any) => {
      qc.invalidateQueries({ queryKey: ["/issues"] });
      qc.invalidateQueries({ queryKey: ["/exclusions"] });
      if (kind === "exclude") {
        const skipped = r?.skipped?.length ? ` ${r.skipped.length} skipped (${r.skipped[0].reason}).` : "";
        toast.success(`${r?.done ?? 0} device${r?.done === 1 ? "" : "s"} excluded from the check; the issue${r?.done === 1 ? " is" : "s are"} closed.${skipped}`);
        qc.invalidateQueries({ queryKey: ["/dashboard/summary"] });
        ids.forEach((id) => qc.invalidateQueries({ queryKey: ["/issues", id] }));
        onDone?.();
        onClose();
        return;
      }
      ids.forEach((id) => qc.invalidateQueries({ queryKey: ["/issues", id] }));
      qc.invalidateQueries({ queryKey: ["/dashboard/summary"] });
      toast.success(`${TITLES[kind!]}: ${ids.length === 1 ? "issue updated" : `${ids.length} issues updated`}`);
      onDone?.();
      onClose();
    },
  });
  useEffect(() => m.reset(), [kind]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!kind) return null;
  const futureOk = until && new Date(until).getTime() > Date.now();
  const valid =
    kind === "ticket" ? number.trim().length > 1 :
    kind === "accept_risk" ? reason.trim().length > 0 && futureOk :
    kind === "exclude" ? reason.trim().length >= 3 && (!until || futureOk) :
    kind === "note" || kind === "resolve" ? note.trim().length > 0 :
    kind === "suppress" ? futureOk : true;
  const active = (users.data ?? []).filter((u) => u.is_active);

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()} title={`${TITLES[kind]}${ids.length > 1 ? ` (${ids.length} issues)` : ""}`} description={DESCRIPTIONS[kind]}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant={kind === "resolve" ? "danger" : "primary"} disabled={!valid} loading={m.isPending} onClick={() => m.mutate()}>{TITLES[kind]}</Button></>}>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (valid) m.mutate(); }}>
        {kind === "assign" && (
          <Field label="Assign to">{(id) => (
            <Select id={id} value={assignee} onChange={(e) => setAssignee(e.target.value)}>
              <option value="">Unassigned</option>
              {active.map((u) => <option key={u.id} value={u.id}>{u.display_name}</option>)}
            </Select>
          )}</Field>
        )}
        {(kind === "ticket" || kind === "accept_risk") && (
          <Field label="Helpdesk ticket number" required={kind === "ticket"} hint={kind === "accept_risk" ? "Optional" : "Linking the same number to several issues groups them under one ticket."}>
            {(id) => <Input id={id} value={number} onChange={(e) => setNumber(e.target.value)} maxLength={64} autoFocus={kind === "ticket"} />}
          </Field>
        )}
        {kind === "ticket" && <Field label="Ticket URL" hint="Optional. Generated from the configured URL template when left empty.">{(id) => <Input id={id} type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" />}</Field>}
        {(kind === "accept_risk" || kind === "exclude") && (
          <>
            <Field label="Reason" required hint={kind === "exclude" ? "Why this device does not need to pass the check." : undefined}>{(id) => <Textarea id={id} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />}</Field>
            <Field label={kind === "exclude" ? "Owner of this exception" : "Responsible engineer"}>{(id) => (
              <Select id={id} value={owner} onChange={(e) => setOwner(e.target.value)}>
                <option value="">Me</option>
                {active.map((u) => <option key={u.id} value={u.id}>{u.display_name}</option>)}
              </Select>
            )}</Field>
          </>
        )}
        {(kind === "accept_risk" || kind === "suppress" || kind === "exclude") && (
          <Field label={kind === "suppress" ? "Suppress until" : kind === "exclude" ? "Expiry (optional)" : "Expiry"} required={kind !== "exclude"}
            hint={kind === "exclude" ? "Leave empty for a permanent exception. With a date, the device is checked again afterwards." : undefined}
            error={until && !futureOk ? "Must be in the future" : undefined}>
            {(id) => <Input id={id} type="datetime-local" value={until} onChange={(e) => setUntil(e.target.value)} />}
          </Field>
        )}
        {kind !== "accept_risk" && kind !== "exclude" && (
          <Field label={kind === "resolve" ? "Justification" : kind === "ticket" ? "Notes" : "Note"} required={kind === "note" || kind === "resolve"}>
            {(id) => <Textarea id={id} value={note} onChange={(e) => setNote(e.target.value)} autoFocus={kind === "note" || kind === "resolve" || kind === "acknowledge"} />}
          </Field>
        )}
        <ErrorNote error={m.error} />
      </form>
    </Dialog>
  );
}
