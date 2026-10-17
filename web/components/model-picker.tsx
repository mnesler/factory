"use client";
import { useQuery } from "@tanstack/react-query";
import { Cpu } from "lucide-react";
import { useState } from "react";
import { api, type StageModel } from "@/lib/api";
import { cn } from "@/lib/utils";
import { Input, Label } from "./ui/inputs";

const GROUPS: { title: string; ids: string[] }[] = [
  { title: "Coding stages", ids: ["codergen", "plan", "author_acceptance", "implement"] },
  { title: "Checking stages", ids: ["review", "tier1", "tier2"] },
];

/**
 * Per-stage model overrides for a new run. Blank keeps the default shown as the placeholder; "All coding stages"
 * sets Plan, Tests and Implement at once unless one of them is set too. Values are OpenRouter slugs.
 */
export function ModelPicker({ value, onChange }: { value: Record<string, string>; onChange: (v: Record<string, string>) => void }) {
  const { data = [] } = useQuery({ queryKey: ["models"], queryFn: api.models });
  const [open, setOpen] = useState(false);
  const byId = Object.fromEntries(data.map((m) => [m.id, m]));
  const set = Object.values(value).filter(Boolean).length;
  const suggestions = [...new Set(data.map((m) => m.default))].sort();
  // A run-wide "All coding stages" value beats per-stage config, so it is what a blank coding stage will use.
  const placeholder = (id: string) =>
    (["plan", "author_acceptance", "implement"].includes(id) && value.codergen) || byId[id]?.default;
  return (
    <div className="rounded-md border" data-testid="model-picker">
      <button type="button" className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Cpu className="size-4 text-muted-foreground" aria-hidden />
        <span className="font-medium">Models per stage</span>
        <span className="ml-auto text-xs text-muted-foreground">{set ? `${set} override${set === 1 ? "" : "s"}` : "defaults"}</span>
      </button>
      {open && (
        <div className="space-y-3 border-t p-3">
          <datalist id="model-slugs">{suggestions.map((s) => <option key={s} value={s} />)}</datalist>
          {GROUPS.map((g) => (
            <fieldset key={g.title} className="space-y-2">
              <legend className="mb-1 text-xs font-semibold uppercase text-muted-foreground">{g.title}</legend>
              {g.ids.filter((id) => byId[id]).map((id) => (
                <div key={id} className="grid grid-cols-[10rem_1fr] items-center gap-2">
                  <Label htmlFor={`model-${id}`} className={cn("text-sm", id === "codergen" && "font-medium")}>{byId[id].label}</Label>
                  <Input
                    id={`model-${id}`} list="model-slugs" className="h-8 font-mono text-xs"
                    placeholder={placeholder(id)}
                    value={value[id] ?? ""}
                    onChange={(e) => onChange({ ...value, [id]: e.target.value })}
                  />
                </div>
              ))}
            </fieldset>
          ))}
          <p className="text-xs text-muted-foreground">
            OpenRouter model slugs, like <span className="font-mono">anthropic/claude-sonnet-5.5</span>. Leave blank for the default. Defaults come
            from <span className="font-mono">[models]</span> in config.toml (<span className="font-mono">plan</span>,{" "}
            <span className="font-mono">author_acceptance</span>, <span className="font-mono">implement</span>, <span className="font-mono">review</span>, …).
          </p>
        </div>
      )}
    </div>
  );
}

/** The models a run uses, per stage; overrides are highlighted. */
export function RunModels({ models }: { models: StageModel[] }) {
  const shown = models.filter((m) => m.id !== "codergen");
  return (
    <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground" data-testid="run-models">
      <Cpu className="size-3.5" aria-label="Models" />
      {shown.map((m) => (
        <span key={m.id} title={m.overridden ? "Set for this run" : "Default from config"}>
          {m.label.replace(/ \(.*\)/, "")}: <span className={cn("font-mono", m.overridden && "font-semibold text-foreground")}>{m.model}</span>
        </span>
      ))}
    </p>
  );
}
