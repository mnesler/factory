"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Pencil, Plus, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label, NativeSelect, Textarea } from "@/components/ui/inputs";
import { api, LESSON_KINDS, OVERLAY_TARGETS, type Lesson, type Overlay } from "@/lib/api";
import { StatusBadge } from "@/lib/status";
import { runHref } from "@/lib/utils";

const FILTERS = ["proposed", "accepted", "applied", "rejected", "all"] as const;

function resultText(l: Lesson): string | null {
  const r = l.result ?? {};
  if (r.pr) return `PR #${r.pr} opened`;
  if (r.merged_into) return `merged into ${r.merged_into}`;
  if (r.branch) return `branch ${r.branch}: merge it to put the note in effect`;
  if (r.already_present) return "already in .factory/notes.md";
  if (r.overlay_id) return `overlay #${r.overlay_id}`;
  if (r.memory_id) return `memory #${r.memory_id}`;
  return null;
}

function LessonCard({ lesson, onChange }: { lesson: Lesson; onChange: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(lesson.text);
  const [merge, setMerge] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onChange();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const kind = LESSON_KINDS[lesson.kind];
  const standaloneNote = lesson.kind === "project_note" && lesson.repo?.startsWith("/");
  const result = resultText(lesson);
  return (
    <Card data-testid={`lesson-${lesson.id}`}>
      <CardHeader className="pb-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="secondary">{kind.label}</Badge>
          {lesson.target && <Badge variant="outline">{lesson.target}</Badge>}
          <StatusBadge status={lesson.status === "proposed" ? "pending" : lesson.status === "rejected" ? "skipped" : "success"} />
          <span className="text-xs text-muted-foreground">{lesson.status}</span>
          <span className="ml-auto text-xs text-muted-foreground" title="Runs whose post-mortem produced this lesson">
            seen in {lesson.occurrences} run{lesson.occurrences === 1 ? "" : "s"}
          </span>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {editing ? (
          <Textarea value={text} onChange={(e) => setText(e.target.value)} aria-label="Lesson text" />
        ) : (
          <p className="whitespace-pre-wrap text-sm">{lesson.text}</p>
        )}
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {lesson.signature && <span className="font-mono">{lesson.signature}</span>}
          {lesson.repo && <span className="truncate">{lesson.repo}</span>}
          <span>
            runs:{" "}
            {lesson.run_ids.map((r, i) => (
              <span key={r}>
                {i > 0 && ", "}
                <Link className="hover:underline" href={runHref(r)}>{r}</Link>
              </span>
            ))}
          </span>
          {result && <span>{result}</span>}
        </div>
        {error && <p className="text-sm text-status-failed">{error}</p>}
        {lesson.status === "proposed" && (
          <div className="flex flex-wrap items-center gap-2">
            {editing ? (
              <>
                <Button size="sm" disabled={busy || !text.trim()} onClick={() => act(async () => { await api.editLesson(lesson.id, text); setEditing(false); })}>
                  <Check /> Save
                </Button>
                <Button size="sm" variant="ghost" onClick={() => { setEditing(false); setText(lesson.text); }}>Cancel</Button>
              </>
            ) : (
              <>
                <Button size="sm" disabled={busy} onClick={() => act(() => api.acceptLesson(lesson.id, merge))}>
                  <Check /> {kind.accept}
                </Button>
                {standaloneNote && (
                  <label className="flex items-center gap-1.5 text-xs">
                    <input type="checkbox" checked={merge} onChange={(e) => setMerge(e.target.checked)} />
                    also merge into the start branch
                  </label>
                )}
                <Button size="sm" variant="outline" disabled={busy} onClick={() => setEditing(true)}>
                  <Pencil /> Edit
                </Button>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => act(() => api.rejectLesson(lesson.id))}>
                  <X /> Reject
                </Button>
              </>
            )}
          </div>
        )}
        {lesson.status === "accepted" && standaloneNote && lesson.result?.branch && !lesson.result?.merged_into && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => act(() => api.acceptLesson(lesson.id, true))}>
            Merge notes branch
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function Overlays({ overlays, onChange }: { overlays: Overlay[]; onChange: () => void }) {
  const [target, setTarget] = useState<string>("implement");
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Prompt overlays</CardTitle>
        <CardDescription>
          Guidance appended to Factory&apos;s own prompts on this install. A run uses the overlays active when it was created.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {overlays.length === 0 && <p className="text-sm text-muted-foreground">No overlays yet.</p>}
        <ul className="divide-y">
          {overlays.map((o) => (
            <li key={o.id} className="flex flex-wrap items-start gap-2 py-2" data-testid={`overlay-${o.id}`}>
              <Badge variant="outline">{o.target}</Badge>
              <StatusBadge status={o.status === "active" ? "success" : "skipped"} />
              <p className="min-w-0 flex-1 whitespace-pre-wrap text-sm">{o.text}</p>
              {o.lesson_id && <span className="text-xs text-muted-foreground">lesson #{o.lesson_id}</span>}
              <Button size="sm" variant="ghost" onClick={async () => { await api.overlayAction(o.id, o.status === "active" ? "disable" : "enable"); onChange(); }}>
                {o.status === "active" ? "Disable" : "Enable"}
              </Button>
            </li>
          ))}
        </ul>
        <div className="grid gap-2 sm:grid-cols-[12rem_1fr_auto] sm:items-end">
          <div className="space-y-1">
            <Label htmlFor="overlay-target">Target</Label>
            <NativeSelect id="overlay-target" value={target} onChange={(e) => setTarget(e.target.value)}>
              {OVERLAY_TARGETS.map((t) => <option key={t} value={t}>{t}</option>)}
            </NativeSelect>
          </div>
          <div className="space-y-1">
            <Label htmlFor="overlay-text">Guidance</Label>
            <Textarea id="overlay-text" className="min-h-9" value={text} onChange={(e) => setText(e.target.value)} placeholder="Always run the full test suite before finishing." />
          </div>
          <Button
            disabled={!text.trim()}
            onClick={async () => {
              setError(null);
              try {
                await api.addOverlay(target, text);
                setText("");
                onChange();
              } catch (e) {
                setError((e as Error).message);
              }
            }}
          >
            <Plus /> Add
          </Button>
        </div>
        {error && <p className="text-sm text-status-failed">{error}</p>}
      </CardContent>
    </Card>
  );
}

export default function LessonsPage() {
  const qc = useQueryClient();
  const [filter, setFilter] = useState<(typeof FILTERS)[number]>("proposed");
  const lessons = useQuery({ queryKey: ["lessons"], queryFn: api.lessons, refetchInterval: 15000 });
  const overlays = useQuery({ queryKey: ["overlays"], queryFn: api.overlays });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["lessons"] });
    qc.invalidateQueries({ queryKey: ["overlays"] });
  };
  const all = lessons.data ?? [];
  const shown = filter === "all" ? all : all.filter((l) => l.status === filter);
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <h1 className="text-xl font-semibold">Lessons</h1>
        <p className="text-sm text-muted-foreground">
          What post-mortems of failed and costly runs suggest changing. Nothing here takes effect until you accept it, except memory lessons,
          which still have to prove themselves before Tier 0 uses them.
        </p>
      </div>
      <div className="flex flex-wrap gap-1" role="tablist" aria-label="Filter lessons">
        {FILTERS.map((f) => (
          <Button key={f} size="sm" role="tab" aria-selected={filter === f} variant={filter === f ? "secondary" : "ghost"} onClick={() => setFilter(f)}>
            {f} {f !== "all" && <span className="text-muted-foreground">{all.filter((l) => l.status === f).length}</span>}
          </Button>
        ))}
      </div>
      {shown.length === 0 && <p className="text-sm text-muted-foreground">No {filter === "all" ? "" : filter} lessons.</p>}
      <div className="grid gap-3 lg:grid-cols-2">
        {shown.map((l) => <LessonCard key={`${l.id}:${l.status}:${l.text}`} lesson={l} onChange={refresh} />)}
      </div>
      <Overlays overlays={overlays.data ?? []} onChange={refresh} />
    </div>
  );
}
