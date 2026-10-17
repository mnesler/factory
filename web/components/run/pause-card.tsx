"use client";
import { useState } from "react";
import { ShieldAlert } from "lucide-react";
import { api, ACTION_LABELS, type Pause } from "@/lib/api";
import { Button } from "../ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../ui/card";
import { Textarea } from "../ui/inputs";

/** The human-in-the-loop card: every action the API allows for this signal, and nothing else (Section 11.6). */
export function PauseCard({ runId, pause, window: win }: { runId: string; pause: Pause; window?: unknown }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState<string | null>(null);
  const actions = pause.actions ?? [];
  const label = (a: string) =>
    pause.signal === "plan_approval" && a === "approve" ? "Approve: continue to Implement"
      : pause.signal === "plan_approval" && a === "steer" ? "Steer: revise the plan with your message"
      : ACTION_LABELS[a] ?? a;
  const act = async (action: string) => {
    setBusy(action);
    setError(null);
    try {
      await api.resume(runId, action, message, pause.pause_id);
      setSent(action);
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(null);
    }
  };
  return (
    <Card className="border-status-escalated" data-testid="pause-card" data-pause-id={pause.pause_id}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-status-escalated">
          <ShieldAlert className="size-5" aria-hidden /> Needs you: {pause.signal}
        </CardTitle>
        <CardDescription>
          At <strong>{pause.node_id}</strong>. {pause.summary}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {pause.verdicts && pause.verdicts.length > 0 && (
          <div className="space-y-1 text-sm">
            {pause.verdicts.map((v, i) => (
              <div key={i} className="rounded-md border p-2" data-testid="pause-verdict">
                <div className="font-medium">
                  Tier {v.tier}: {v.action} {v.confidence != null && <span className="text-muted-foreground">({v.confidence.toFixed(2)})</span>}
                </div>
                {v.steering_message && <div className="text-muted-foreground">“{v.steering_message}”</div>}
                {v.rationale && <div className="text-xs text-muted-foreground">{v.rationale}</div>}
              </div>
            ))}
          </div>
        )}
        {win != null && (
          <details className="text-xs">
            <summary className="cursor-pointer text-muted-foreground">Window</summary>
            <pre className="mt-1 max-h-64 overflow-auto rounded bg-muted p-2">{JSON.stringify(win, null, 1)}</pre>
          </details>
        )}
        <Textarea
          placeholder="Message (required for steer; included with restart and abort)"
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          data-testid="pause-message"
        />
        <div className="flex flex-wrap gap-2">
          {actions.map((a) => (
            <Button
              key={a}
              variant={a === "abort_run" ? "destructive" : a === "approve" || a === "continue" ? "default" : "outline"}
              disabled={busy !== null || sent !== null || (a === "steer" && !message)}
              onClick={() => act(a)}
              data-action={a}
              title={label(a)}
            >
              {label(a)}
            </Button>
          ))}
        </div>
        {sent && <p className="text-sm text-muted-foreground">Sent “{sent}”. Waiting for the run to resume…</p>}
        {error && <p className="text-sm text-status-failed">{error}</p>}
      </CardContent>
    </Card>
  );
}
