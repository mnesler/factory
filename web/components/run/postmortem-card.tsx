"use client";
import { useQuery } from "@tanstack/react-query";
import { FileSearch } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api, LESSON_KINDS, type Postmortem } from "@/lib/api";
import { StatusBadge } from "@/lib/status";

function Lessons({ ids }: { ids: number[] }) {
  const { data = [] } = useQuery({ queryKey: ["lessons", ids.join(",")], queryFn: api.lessons, enabled: ids.length > 0 });
  const mine = data.filter((l) => ids.includes(l.id));
  if (!mine.length) return null;
  return (
    <ul className="space-y-1.5">
      {mine.map((l) => (
        <li key={l.id} className="flex flex-wrap items-start gap-2 text-sm">
          <Badge variant="secondary">{LESSON_KINDS[l.kind].label}</Badge>
          <span className="min-w-0 flex-1">{l.text}</span>
          <Link className="text-xs text-muted-foreground hover:underline" href="/lessons/">
            {l.status}
            {l.occurrences > 1 && ` · seen in ${l.occurrences} runs`}
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** The run's post-mortems (Section 12.3), newest first, with a button to run one now. */
export function PostmortemCard({ runId, postmortems }: { runId: string; postmortems: Postmortem[] }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const shown = postmortems.filter((p) => p.status !== "skipped");
  const pending = shown.some((p) => p.status === "pending");
  return (
    <Card data-testid="postmortem">
      <CardHeader className="flex-row items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2 text-base">
          <FileSearch className="size-4" aria-hidden /> Post-mortem
        </CardTitle>
        <Button
          size="sm"
          variant="outline"
          disabled={busy || pending}
          onClick={async () => {
            setBusy(true);
            setError(null);
            try {
              await api.runPostmortem(runId);
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          {pending ? "Running…" : shown.length ? "Run again" : "Run post-mortem"}
        </Button>
      </CardHeader>
      <CardContent className="space-y-4">
        {error && <p className="text-sm text-status-failed">{error}</p>}
        {!shown.length && (
          <p className="text-sm text-muted-foreground">
            {postmortems.length ? "This run did not qualify for an automatic post-mortem." : "No post-mortem yet."}
          </p>
        )}
        {shown.map((p) => (
          <div key={p.id} className="space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <StatusBadge status={p.status === "done" ? "success" : p.status === "error" ? "failed" : "running"} />
              <span>trigger {p.trigger.replace(/_/g, " ")}</span>
              {p.root_cause && <Badge variant="outline">root cause: {p.root_cause.replace(/_/g, " ")}</Badge>}
              {p.first_bad_event && <span className="font-mono text-xs text-muted-foreground">first bad event #{p.first_bad_event}</span>}
            </div>
            {p.narrative && <p className="whitespace-pre-wrap text-sm">{p.narrative}</p>}
            {p.error && <p className="text-sm text-status-failed">{p.error}</p>}
            <Lessons ids={p.lesson_ids} />
            {p.dropped.length > 0 && (
              <details className="text-xs text-muted-foreground">
                <summary>{p.dropped.length} lesson(s) dropped by validation</summary>
                <ul className="mt-1 list-disc pl-5">
                  {p.dropped.map((d, i) => <li key={i}>{d.kind}: {d.text.slice(0, 120)} ({d.reason})</li>)}
                </ul>
              </details>
            )}
          </div>
        ))}
      </CardContent>
    </Card>
  );
}
