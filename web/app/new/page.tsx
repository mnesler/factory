"use client";
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { ModelPicker } from "@/components/model-picker";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, NativeSelect, Textarea } from "@/components/ui/inputs";
import { api } from "@/lib/api";
import { runHref } from "@/lib/utils";

export default function NewRunPage() {
  const router = useRouter();
  const repos = useQuery({ queryKey: ["repos"], queryFn: api.repos });
  const health = useQuery({ queryKey: ["health"], queryFn: api.health });
  const [goal, setGoal] = useState("");
  const [repo, setRepo] = useState("");
  const [newRepo, setNewRepo] = useState("");
  const [approvePlan, setApprovePlan] = useState(false);
  const [graph, setGraph] = useState("default");
  const [issue, setIssue] = useState("");
  const [models, setModels] = useState<Record<string, string>>({});
  const [suite, setSuite] = useState("");
  const [error, setError] = useState<string | null>(null);
  const start = async (body: Record<string, unknown>) => {
    setError(null);
    try {
      const res = await api.start(body);
      router.push(runHref(res.run_id));
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <div className="grid max-w-5xl gap-4 md:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle>Standalone run</CardTitle>
          <CardDescription>Pick a local repository, or create a new one, and describe the goal.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="goal">Goal</Label>
            <Textarea id="goal" value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="Write a CLI that …" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="repo">Repository</Label>
            <NativeSelect id="repo" value={repo} onChange={(e) => setRepo(e.target.value)}>
              <option value="">New repository…</option>
              {(repos.data ?? []).map((r) => (
                <option key={r.path} value={r.path}>{r.path}</option>
              ))}
            </NativeSelect>
          </div>
          {!repo && (
            <div className="space-y-1">
              <Label htmlFor="newrepo">New repository name</Label>
              <Input id="newrepo" value={newRepo} onChange={(e) => setNewRepo(e.target.value)} placeholder="tsp-solver" />
            </div>
          )}
          <div className="flex gap-4">
            <div className="space-y-1">
              <Label htmlFor="graph">Graph</Label>
              <NativeSelect id="graph" value={graph} onChange={(e) => setGraph(e.target.value)}>
                <option value="default">default</option>
                <option value="parallel-example">parallel-example</option>
              </NativeSelect>
            </div>
            <label className="flex items-end gap-2 text-sm">
              <input type="checkbox" checked={approvePlan} onChange={(e) => setApprovePlan(e.target.checked)} /> Approve the plan first
            </label>
          </div>
          <ModelPicker value={models} onChange={setModels} suite={suite} onSuite={setSuite} />
          <Button
            disabled={!goal || (!repo && !newRepo)}
            onClick={() => start({ goal, graph, approve_plan: approvePlan, models, ...(suite ? { suite } : {}), ...(repo ? { repo } : { new_repo: newRepo }) })}
          >
            Start run
          </Button>
        </CardContent>
      </Card>
      {health.data?.forge && (
        <Card>
          <CardHeader>
            <CardTitle>Queue a forge issue</CardTitle>
            <CardDescription>Same as adding the factory/ready label.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <Input value={issue} onChange={(e) => setIssue(e.target.value)} placeholder="owner/repo#12" />
            <Button disabled={!issue} onClick={() => start({ issue })}>Queue issue</Button>
          </CardContent>
        </Card>
      )}
      {error && <p className="text-sm text-status-failed md:col-span-2">{error}</p>}
    </div>
  );
}
