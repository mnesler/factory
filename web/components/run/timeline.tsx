"use client";
import { useState } from "react";
import { ChevronDown, ChevronRight, ExternalLink, FileDiff, Gavel, Mail, Play, Square, TriangleAlert, Wrench } from "lucide-react";
import { api, type GitView, type RunEvent } from "@/lib/api";
import { StatusBadge } from "@/lib/status";
import { editorHref, shortSha } from "@/lib/utils";
import { Button } from "../ui/button";
import { DiffView } from "./diff-view";

function Output({ text, blob }: { text: string; blob?: string | null }) {
  const [full, setFull] = useState<string | null>(null);
  return (
    <div>
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 font-mono text-xs">{full ?? text}</pre>
      {blob && !full && (
        <Button size="sm" variant="link" onClick={async () => setFull(await api.blob(blob))}>
          Show full output
        </Button>
      )}
    </div>
  );
}

/** A repo-relative path as a link into the run's workspace in your editor, when the workspace exists. */
function PathLink({ git, path, line, children }: { git?: GitView; path: string; line?: number | null; children?: React.ReactNode }) {
  if (!git?.work_dir) return <>{children ?? path}</>;
  return (
    <a className="inline-flex items-center gap-0.5 font-mono hover:underline" href={editorHref(git.editor_url, `${git.work_dir}/${path}`, line)}
      title={`Open ${git.work_dir}/${path} in your editor`} onClick={(ev) => ev.stopPropagation()}>
      {children ?? path}
      <ExternalLink className="size-3 text-muted-foreground" aria-hidden />
    </a>
  );
}

function ToolCall({ runId, e, git }: { runId: string; e: RunEvent; git?: GitView }) {
  const [open, setOpen] = useState(false);
  const [diff, setDiff] = useState<string | null>(null);
  const p = e.payload;
  const what = p.args?.path ?? p.args?.command ?? p.args?.pattern ?? "";
  const changed = p.sha && p.base_sha && p.sha !== p.base_sha;
  return (
    <div className="rounded-md border p-2" data-testid="tool-call">
      <div
        role="button" tabIndex={0} aria-expanded={open} className="flex w-full cursor-pointer items-center gap-2 text-left text-sm"
        onClick={() => setOpen(!open)} onKeyDown={(ev) => (ev.key === "Enter" || ev.key === " ") && (ev.preventDefault(), setOpen(!open))}
      >
        {open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
        <Wrench className="size-4 text-muted-foreground" aria-hidden />
        <span className="font-mono">{p.tool}</span>
        <span className="truncate text-muted-foreground">
          {p.args?.path ? <PathLink git={git} path={String(p.args.path)} /> : String(what).slice(0, 120)}
        </span>
        {p.error && <span className="ml-auto text-xs text-status-failed">error</span>}
        {p.exit_code != null && <span className="ml-auto text-xs text-muted-foreground">exit {p.exit_code}</span>}
      </div>
      {open && (
        <div className="mt-2 space-y-2">
          <Output text={p.output} blob={p.blob} />
          {changed && !diff && (
            <Button size="sm" variant="outline" onClick={async () => setDiff((await api.diff(runId, p.base_sha, p.sha)).diff)}>
              <FileDiff /> Diff {shortSha(p.base_sha)}…{shortSha(p.sha)}
            </Button>
          )}
          {diff != null && <DiffView diff={diff} />}
        </div>
      )}
    </div>
  );
}

function Row({ icon, children }: { icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-2 text-sm">
      <span className="mt-0.5 text-muted-foreground">{icon}</span>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

/** One node's history: tool rounds with diffs, watchdog trips, verdicts and handoffs inline. */
export function Timeline({ runId, events, git }: { runId: string; events: RunEvent[]; git?: GitView }) {
  if (!events.length) return <p className="text-sm text-muted-foreground">No events for this node yet.</p>;
  return (
    <div className="space-y-2" data-testid="timeline">
      {events.map((e) => {
        const p = e.payload;
        switch (e.kind) {
          case "node_started":
            return <Row key={e.id} icon={<Play className="size-4" />}>Started (visit {p.visit}) at {shortSha(p.sha)}</Row>;
          case "node_outcome":
            return (
              <Row key={e.id} icon={<Square className="size-4" />}>
                <StatusBadge status={p.outcome.status} /> {p.outcome.notes || p.outcome.failure_reason}
              </Row>
            );
          case "tool_call":
            return <ToolCall key={e.id} runId={runId} e={e} git={git} />;
          case "watchdog_events":
            return (
              <Row key={e.id} icon={<TriangleAlert className="size-4 text-status-paused" />}>
                Watchdog: <strong>{p.signal}</strong> <span className="text-muted-foreground">{p.signature}</span>
                {p.suppressed && <span className="text-muted-foreground"> (suppressed by cooldown)</span>}
              </Row>
            );
          case "judge_verdicts":
            return (
              <Row key={e.id} icon={<Gavel className="size-4 text-status-escalated" />}>
                Tier {p.tier} verdict: <strong>{p.action}</strong>
                {p.confidence != null && ` (${Number(p.confidence).toFixed(2)})`} {p.steering_message && `— “${p.steering_message}”`}
              </Row>
            );
          case "handoffs":
            return (
              <Row key={e.id} icon={<Mail className="size-4" />}>
                Handoff ({p.kind}) from {p.from_node}: {p.payload?.action} {p.payload?.message && `— “${p.payload.message}”`}
              </Row>
            );
          case "verify":
            return (
              <Row key={e.id} icon={<Gavel className="size-4" />}>
                Verify {p.ok ? "passed" : `failed: ${(p.failing_ids ?? []).join(", ")}`}
                {p.tamper?.length ? <span className="text-status-failed"> — tamper: {p.tamper.join(", ")}</span> : null}
              </Row>
            );
          case "check_red":
            return <Row key={e.id} icon={<Gavel className="size-4" />}>CheckRed: {p.result} {(p.invalid ?? []).join("; ")}</Row>;
          case "review_verdicts":
            return (
              <Row key={e.id} icon={<Gavel className="size-4" />}>
                Review of {shortSha(p.sha)}: <strong>{p.decision}</strong>
                <ul className="ml-4 list-disc">
                  {(p.findings ?? []).map((f: any, i: number) => (
                    <li key={i}>
                      [{f.severity}]{" "}
                      {f.path && <PathLink git={git} path={f.path} line={f.line}>{`${f.path}${f.line ? `:${f.line}` : ""}`}</PathLink>}{" "}
                      {f.message}
                    </li>
                  ))}
                </ul>
              </Row>
            );
          case "ci_results":
            return <Row key={e.id} icon={<Gavel className="size-4" />}>CI on {shortSha(p.sha)}: {p.result}</Row>;
          case "restart_node":
            return <Row key={e.id} icon={<Play className="size-4" />}>Restarted: {p.message}</Row>;
          default:
            return null;
        }
      })}
    </div>
  );
}
