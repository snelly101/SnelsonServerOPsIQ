/**
 * When one category of an integration was last collected, how it is scheduled, and a button to collect it now.
 * Used on screens whose data is not collected continuously (Trend component versions: once a day).
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { RelativeTime } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/utils";

export interface CollectionStatus {
  instance_id: string; instance_name: string; category: string; label: string; enabled: boolean; integration_enabled: boolean;
  daily_at: string | null; interval_minutes: number | null; next_run_at: string | null; timezone: string;
  running: boolean; more_rounds_due: boolean; last_success_at: string | null;
  last_run: { id: string; status: string; trigger: string; started_at: string; finished_at: string | null; error_class: string | null; error_message: string | null; received_count: number } | null;
}

/** How the category is scheduled, in words: "once a day at 10:00 (Europe/London)". */
export function scheduleText(st: Pick<CollectionStatus, "enabled" | "integration_enabled" | "daily_at" | "interval_minutes" | "timezone">): string {
  if (!st.integration_enabled) return "not scheduled: the integration is disabled";
  if (!st.enabled) return "not scheduled: run it by hand";
  if (st.daily_at) return `once a day at ${st.daily_at} (${st.timezone})`;
  const m = st.interval_minutes ?? 0;
  if (!m) return "not scheduled";
  if (m % 1440 === 0) return m === 1440 ? "once a day" : `every ${m / 1440} days`;
  if (m % 60 === 0) return m === 60 ? "every hour" : `every ${m / 60} hours`;
  return `every ${m} minutes`;
}

/** What to say when the newest attempt did not succeed - and nothing when the last word was a success. */
export function latestProblem(st: Pick<CollectionStatus, "last_run" | "last_success_at">): string | null {
  const r = st.last_run;
  if (!r || ["success", "partial", "skipped"].includes(r.status)) return null;
  const when = r.finished_at ?? r.started_at;
  if (st.last_success_at && Date.parse(st.last_success_at) > Date.parse(when)) return null;
  const why = r.error_message ? `: ${r.error_message.replace(/[.\s]*$/, "")}.` : ".";
  return `The latest attempt (${formatDateTime(when)}) did not succeed${why}${st.last_success_at ? " The figures below are from the last successful read." : ""}`;
}

/** Is a read in progress? A pass in rounds counts as in progress until its last round is done. */
export const isReading = (st: Pick<CollectionStatus, "running" | "more_rounds_due"> | undefined): boolean => Boolean(st && (st.running || st.more_rounds_due));

function Note({ instanceId, category, what, showName, refresh }: { instanceId: string; category: string; what: string; showName: boolean; refresh: string[] }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const [asked, setAsked] = useState<number | null>(null);
  const [error, setError] = useState("");
  const q = useQuery<CollectionStatus>({
    queryKey: ["/integrations", instanceId, "collection-status", category],
    queryFn: () => api.get(`/integrations/${instanceId}/collection-status`, { category }),
    refetchInterval: (query) => (isReading(query.state.data) || asked !== null ? 4000 : 30_000),
  });
  const st = q.data;
  const reading = isReading(st);
  // asked for by hand: waiting until a run that started after the request shows up
  const lastStart = st?.last_run ? Date.parse(st.last_run.started_at) : 0;
  const waiting = asked !== null && !reading && lastStart < asked;
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !reading && !waiting) {  // a read has just finished: the screen's figures are out of date
      refresh.forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
      setAsked(null);
    }
    was.current = reading || waiting;
  }, [reading, waiting]);  // eslint-disable-line react-hooks/exhaustive-deps
  if (!st) return null;
  const run = async () => {
    setError("");
    try {
      await api.post(`/integrations/${instanceId}/collect`, { category, full: false });
      setAsked(Date.now() - 2000);
      q.refetch();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const slow = waiting && asked !== null && Date.now() - asked > 45_000;
  const problem = latestProblem(st);
  return (
    <div className="mb-2 flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 rounded border border-border bg-muted/30 px-3 py-2 text-xs">
      <div>
        <p>
          <span className="font-medium">{what}{showName ? ` (${st.instance_name})` : ""}</span>{" "}
          {st.last_success_at ? <>last read <RelativeTime value={st.last_success_at} /> <span className="text-fg-subtle">({formatDateTime(st.last_success_at)})</span></> : <span className="text-warn">not read yet</span>}
          <span className="text-fg-subtle"> · read {scheduleText(st)}</span>
          {st.enabled && st.next_run_at && !reading && <span className="text-fg-subtle"> · next <RelativeTime value={st.next_run_at} /></span>}
        </p>
        {(reading || waiting) && <p role="status" className="mt-0.5 flex items-center gap-1.5 text-accent"><span className="size-3 animate-spin rounded-full border-2 border-accent border-r-transparent" aria-hidden />{reading ? "Reading now - this takes a few minutes; the list updates when it has finished." : "Queued - waiting for a collection worker…"}</p>}
        {slow && <p className="mt-0.5 text-warn">No worker has picked this up yet. Check that collection workers are running (Administration → Application Health).</p>}
        {problem && !reading && <p role="alert" className="mt-0.5 text-warn">{problem}</p>}
        {error && <p role="alert" className="mt-0.5 text-crit">{error}</p>}
      </div>
      {can("collect.trigger") && <Button size="sm" onClick={run} disabled={reading || waiting || !st.integration_enabled} title={st.integration_enabled ? "Read the versions from Trend now, for every endpoint" : "The integration is disabled"}><RefreshCw />Run now</Button>}
    </div>
  );
}

export function CollectionNote({ type, category, instanceId, what, refresh = [] }: { type: string; category: string; instanceId?: string; what: string; refresh?: string[] }) {
  const list = useQuery<{ id: string; type_key: string; enabled: boolean }[]>({ queryKey: ["/integrations"], queryFn: () => api.get("/integrations"), staleTime: 60_000, enabled: !instanceId });
  const ids = instanceId ? [instanceId] : (list.data ?? []).filter((i) => i.type_key === type).map((i) => i.id);
  return <>{ids.map((id) => <Note key={id} instanceId={id} category={category} what={what} showName={ids.length > 1} refresh={refresh} />)}</>;
}
