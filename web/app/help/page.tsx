import { Activity, Brain, Gauge, Inbox, Lightbulb, Plus, Rocket, Server, Settings, Siren } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

type Tab = {
  id: string;
  href: string;
  label: string;
  Icon: typeof Activity;
  summary: string;
  see: ReactNode[];
  do: ReactNode[];
  when: string;
};

const TABS: Tab[] = [
  {
    id: "runs",
    href: "/",
    label: "Runs",
    Icon: Activity,
    summary:
      "The home page. A list of every job Factory has worked on or is working on now, newest first. Each job is called a run.",
    see: [
      <><strong>Status</strong>: running, succeeded, failed, paused (waiting for you) or stopped.</>,
      <><strong>Goal or issue</strong>: what the run was asked to do.</>,
      <><strong>Needs you</strong>: cards at the top for runs waiting on you, either a decision to make or a finished change to apply.</>,
      <><strong>Stage</strong>: where the run is in Plan → Tests → Build → Review → Deliver, and the step inside it, such as Build · Implement (see “How a run works” below).</>,
      <><strong>Round</strong>: how many times it has gone back to fix its work, out of the most it is allowed.</>,
      <><strong>Tokens</strong>: roughly how much AI work the run has used. More tokens means a higher bill.</>,
    ],
    do: [
      "Click any row to open that run and watch it live.",
      <>A run’s page reads top to bottom: the five <strong>stages</strong>, a <strong>Next step</strong> line saying what is happening and whether you need to act, then the details.</>,
      <>The <strong>Changes</strong> tab shows the work itself, like a short git log: every snapshot the AI made, the files it changed with lines added and removed, and the diff. Click a file to see its diff or its full contents; the arrow icon opens it in your editor and the copy icon copies its path.</>,
      <>When a standalone run finishes, the <strong>Next step</strong> line offers <strong>Merge</strong> into your repository, <strong>Download patch</strong> or <strong>New repo</strong>. Nothing touches your checkout until you choose one.</>,
      <>On a run’s page, type a message in <strong>Steer</strong> to give the AI a hint while it works, or press <strong>Stop</strong> to end it.</>,
      <>If a run shows a yellow <strong>Factory needs your decision</strong> line, it has paused and is waiting for you. Read the summary in the card below it and pick one of the buttons.</>,
      <>When a run has finished, the <strong>Post-mortem</strong> card explains what went wrong (or what was expensive) and suggests lessons.</>,
    ],
    when: "Check here first. It tells you what is happening and whether anything is waiting on you.",
  },
  {
    id: "new",
    href: "/new/",
    label: "New run",
    Icon: Plus,
    summary: "Where you ask Factory to do something new.",
    see: [
      <><strong>Standalone run</strong>: describe what you want built in plain words and choose which project (repository) it should work in, or name a new one.</>,
      <><strong>Queue a forge issue</strong>: if your team writes tasks as issues in Gitea, enter the issue’s reference (like <code>team/app#12</code>) to hand it to Factory.</>,
    ],
    do: [
      "Write the goal as you would explain it to a new colleague: what it should do, and how you would know it works.",
      "Press start. You are taken to the run’s page, where you can follow along.",
    ],
    when: "Whenever you have a new piece of work for Factory.",
  },
  {
    id: "queue",
    href: "/queue/",
    label: "Queue",
    Icon: Inbox,
    summary: "The to-do list Factory picks work from, taken from your team’s Gitea issues.",
    see: [
      <><strong>Ready</strong>: issues marked as ready for Factory to pick up.</>,
      <><strong>Needs spec</strong>: issues Factory thinks are too vague to start. Someone should add detail.</>,
      <><strong>Needs human review</strong>: work Factory got stuck on and handed back to a person.</>,
    ],
    do: ["Use it to see what is waiting and which issues need a person’s attention."],
    when: "Only if your team uses Gitea issues. Otherwise this page says forge mode is not configured, which is fine.",
  },
  {
    id: "memory",
    href: "/memory/",
    label: "Memory",
    Icon: Brain,
    summary:
      "Factory’s notebook of problems it has seen before and how they were fixed. When the same problem shows up again, it can apply the fix by itself instead of asking you.",
    see: [
      <><strong>Status</strong>: a fix starts out <em>unconfirmed</em>. It becomes <em>confirmed</em> once it has worked enough times, or when you confirm it. <em>Retired</em> fixes are no longer used.</>,
      <><strong>Signature</strong>: a short name for the kind of problem, such as the AI repeating the same action over and over.</>,
      <><strong>Resolution</strong>: what was done about it, for example a hint given to the AI.</>,
      <><strong>+ / −</strong>: how many times the fix helped, and how many times it did not.</>,
    ],
    do: [
      <><strong>Confirm</strong> a fix you trust, so Factory uses it automatically from now on.</>,
      <><strong>Retire</strong> a fix that is wrong or out of date.</>,
    ],
    when: "Now and then, to clear out bad fixes and approve good ones.",
  },
  {
    id: "lessons",
    href: "/lessons/",
    label: "Lessons",
    Icon: Lightbulb,
    summary:
      "After a run fails, is stopped, or costs more than it should, Factory reviews what happened (a post-mortem) and suggests lessons. This page is where you decide which ones to keep.",
    see: [
      <><strong>Project note</strong>: advice about one particular project, such as “this project’s tests need a database running”. Accepting it adds it to the project’s notes file, which the AI reads before every job.</>,
      <><strong>Factory prompt</strong>: advice about how Factory itself should work on every project. Accepting it adds it to Factory’s standing instructions on this computer.</>,
      <><strong>Memory</strong>: a fix added to the Memory page. It must still prove itself before it is used automatically.</>,
      <><strong>Environment</strong>: a problem with the setup rather than the work, such as running out of AI credit. Accepting it just marks it as seen.</>,
      <><strong>Seen in N runs</strong>: how often the same lesson came up. Lessons that keep coming back are worth acting on.</>,
    ],
    do: [
      <><strong>Accept</strong> lessons that are right, <strong>Edit</strong> the wording first if it needs a tweak, or <strong>Reject</strong> ones that are wrong. A rejected lesson is not suggested again.</>,
      <>Under <strong>Prompt overlays</strong>, switch Factory’s standing instructions on or off, or write your own.</>,
    ],
    when: "After runs fail or need help. Nothing here changes how Factory works until you accept it.",
  },
  {
    id: "calibration",
    href: "/calibration/",
    label: "Calibration",
    Icon: Gauge,
    summary:
      "A report card for Factory’s automatic decisions. When the AI gets stuck, Factory’s reviewers decide whether to nudge it, restart a step or stop. This page shows how often those decisions turned out right.",
    see: [
      <><strong>Tier</strong>: which reviewer made the call. Tier 1 is a quick, cheap check; Tier 2 is a slower, more careful one; Tier 3 is you.</>,
      <><strong>Action</strong>: what the reviewer decided to do.</>,
      <><strong>Precision</strong>: the share of those decisions that worked. 1.00 means every one did.</>,
      <><strong>Threshold</strong>: how sure a reviewer must be before it may act without asking you.</>,
    ],
    do: [
      "Nothing to click. Use it to judge whether the automatic decisions can be trusted. Changing the thresholds is a settings change for whoever runs Factory.",
    ],
    when: "Occasionally, or if Factory is asking you too often (or not often enough).",
  },
  {
    id: "providers",
    href: "/providers/",
    label: "Providers",
    Icon: Server,
    summary:
      "How each AI model behaved on each company that runs it. Factory buys AI through OpenRouter, which sends every request to one of several hosting companies, and the same model can work well on one and badly on another.",
    see: [
      <><strong>Model</strong> and <strong>Host</strong>: the AI model, and the company that answered.</>,
      <><strong>Cut off</strong>: answers that ran on until they hit the length limit. The AI got stuck repeating itself. Factory throws such an answer away and asks again, so the step only fails if it happens three times in a row. Anything above zero is worth a look.</>,
      <><strong>Cost</strong>, <strong>Runs</strong> and <strong>Last used</strong>: what that host has cost, in how many runs, and when it last answered.</>,
      <><strong>Context</strong> and <strong>Max output</strong>: how much text, in tokens, that host lets the AI read and write in one request. A step that grows past the context is refused.</>,
      <><strong>Token limits</strong>: those limits for every model Factory is set to use, with each host listed when you open a model. Settings shows them too.</>,
      <><strong>Blocked hosts</strong>: the companies Factory tells OpenRouter never to use.</>,
    ],
    do: [
      <><strong>Block</strong> a host for one model from its row, or for every model from the box at the bottom. <strong>Unblock</strong> undoes it. It takes effect on the next request, also in runs already going.</>,
      <><strong>Pin</strong> a host for a model to send that model&apos;s requests only to the hosts you pinned, for example the ones with no cut-off answers. <strong>Unpin</strong> undoes it.</>,
      <><strong>Import past runs</strong> fills the table from runs that finished before this page existed. It is safe to press more than once.</>,
    ],
    when: "When runs on a model keep failing for reasons that make no sense, or to compare what models cost.",
  },
  {
    id: "releases",
    href: "/releases/",
    label: "Releases",
    Icon: Rocket,
    summary: "Which version of each app is live where.",
    see: [
      <>One box per app, with three environments: <strong>dev</strong> (for building), <strong>staging</strong> (for final testing) and <strong>prod</strong> (what real users see).</>,
      "For each one: whether it is healthy, which version is running, and links to the change and the run that produced it.",
    ],
    do: ["Follow the links to see what changed in a release. Moving a release to prod always needs a person’s approval in Gitea."],
    when: "To check whether a change has reached users yet. Only used with Gitea.",
  },
  {
    id: "incidents",
    href: "/incidents/",
    label: "Incidents",
    Icon: Siren,
    summary: "Problems spotted in a live app, such as a spike in errors after a release.",
    see: [
      <><strong>Status and severity</strong>: whether it is still open, and how serious it is.</>,
      <><strong>Occurrences</strong>: how many times it has happened.</>,
      <><strong>Suspected change</strong>: the release Factory thinks caused it.</>,
      <><strong>Source run</strong> and <strong>Fix run</strong>: the run that introduced the problem, and the run working on a fix.</>,
      <><strong>Escaped defects</strong>: per project, how many problems slipped past Factory’s checks and reached users. Lower is better.</>,
    ],
    do: ["Follow the links to the issue or the fix. Incidents become issues a person marks ready before Factory fixes them."],
    when: "When something breaks in a live app. Only used with Gitea.",
  },
  {
    id: "settings",
    href: "/settings/",
    label: "Settings",
    Icon: Settings,
    summary: "Choices that apply to every run, starting with which AI models do the work.",
    see: [
      <><strong>Models</strong>: the model suites, with the model each one uses for every stage: <strong>claude</strong> (Opus writes the code), <strong>mixed</strong> (Sonnet writes and reviews, Haiku and DeepSeek do the rest), <strong>budget</strong> (as mixed, with Haiku writing) and <strong>open-weight</strong> (GLM and DeepSeek only).</>,
      <><strong>What a new run uses now</strong>: the model each stage of a new run will use with the current choice.</>,
    ],
    do: [
      <>Pick a suite to make it the default for every run, including runs started from Gitea issues. Pick <strong>config.toml</strong> to go back to the models set there.</>,
      <>A single run can still use a different suite: choose it under <strong>Models per stage</strong> on New run.</>,
    ],
    when: "When you want to switch all of Factory to cheaper or more capable models.",
  },
];

const STAGES: [string, string][] = [
  ["Plan", "The AI reads the goal and writes a plan: the tasks, and how to tell when the job is done."],
  ["AuthorAcceptance", "A fresh AI writes tests that check the finished work, before any work is done."],
  ["CheckRed", "Factory runs those tests to make sure they fail now. A test that passes before any work is done proves nothing."],
  ["Implement", "The AI does the actual work."],
  ["Verify", "Factory runs the tests again. The AI is not allowed to change them, so it cannot cheat. If they fail, it goes back to Implement and tries again (a new round)."],
  ["Review", "A separate AI reviews the work, like a colleague checking it over. (Gitea only.)"],
  ["Publish, CI and merge", "The work is sent for your team’s usual automated checks and then merged. (Gitea only.)"],
  ["Apply", "Standalone runs only: you read the Changes tab and choose how to take the work: merge it into your repository, download a patch, or start a new repository."],
];

const GLOSSARY: [string, string][] = [
  ["Run", "One job given to Factory, from start to finish."],
  ["Repository (repo)", "A project’s folder of code, with its history."],
  ["Steer", "A message you send the AI mid-job to point it in the right direction."],
  ["Paused / Needs you", "Factory stopped to ask a person. Nothing more happens until someone answers."],
  ["Snapshot", "A saved point in the run’s work, made after every change the AI makes. The Changes tab lists them like commits."],
  ["Workspace", "The run’s own copy of your repository, where the AI works. Your checkout is untouched until you apply the run."],
  ["Round", "One attempt at the work. When checks fail, Factory tries again, up to a limit."],
  ["Tokens", "The unit AI services charge by. Roughly, the amount of reading and writing the AI did."],
  ["Post-mortem", "A review after a run ends badly or expensively, explaining what went wrong."],
  ["Gitea / forge", "Optional: a website where a team keeps its code and to-do list. Queue, Releases and Incidents use it."],
];

export default function HelpPage() {
  return (
    <div className="mx-auto max-w-3xl space-y-8 pb-12">
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold">Guide</h1>
        <p className="text-muted-foreground">
          Factory is a helper that writes and fixes software for you using AI. You describe what you want; it plans the work, does it, and checks
          it before calling it done. When it gets stuck, it asks you. This guide explains what each page in the menu on the left is for.
        </p>
      </div>

      <nav aria-label="Tabs in this guide" className="flex flex-wrap gap-2">
        {TABS.map(({ id, label, Icon }) => (
          <a key={id} href={`#${id}`} className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-sm hover:bg-accent">
            <Icon className="size-4" aria-hidden /> {label}
          </a>
        ))}
        <a href="#how" className="inline-flex items-center rounded-md border px-2.5 py-1 text-sm hover:bg-accent">How a run works</a>
        <a href="#words" className="inline-flex items-center rounded-md border px-2.5 py-1 text-sm hover:bg-accent">Words</a>
      </nav>

      <Card>
        <CardHeader><CardTitle className="text-base">The short version</CardTitle></CardHeader>
        <CardContent>
          <ol className="list-decimal space-y-1 pl-5 text-sm">
            <li>Start something from <Link className="underline" href="/new/">New run</Link>.</li>
            <li>Watch it on <Link className="underline" href="/">Runs</Link>. If it shows <strong>Needs you</strong>, answer it.</li>
            <li>When it is done, open the <strong>Changes</strong> tab to read what it did, then apply it from the <strong>Next step</strong> line.</li>
            <li>When runs go wrong, look at <Link className="underline" href="/lessons/">Lessons</Link> and keep the good advice.</li>
            <li>Everything else is for checking up on Factory now and then.</li>
          </ol>
        </CardContent>
      </Card>

      {TABS.map((t) => (
        <section key={t.id} id={t.id} className="scroll-mt-16 space-y-3" data-testid={`help-${t.id}`}>
          <h2 className="flex items-center gap-2 text-lg font-semibold">
            <t.Icon className="size-5" aria-hidden />
            <Link className="hover:underline" href={t.href}>{t.label}</Link>
          </h2>
          <p>{t.summary}</p>
          <div className="grid gap-4 text-sm sm:grid-cols-2">
            <div>
              <h3 className="mb-1 font-medium">What you see</h3>
              <ul className="list-disc space-y-1 pl-5">{t.see.map((s, i) => <li key={i}>{s}</li>)}</ul>
            </div>
            <div>
              <h3 className="mb-1 font-medium">What you can do</h3>
              <ul className="list-disc space-y-1 pl-5">{t.do.map((s, i) => <li key={i}>{s}</li>)}</ul>
            </div>
          </div>
          <p className="text-sm text-muted-foreground"><strong>When to use it:</strong> {t.when}</p>
        </section>
      ))}

      <section id="how" className="scroll-mt-16 space-y-3">
        <h2 className="text-lg font-semibold">How a run works</h2>
        <p className="text-sm">
          On a run’s page the steps are grouped into five stages: Plan, Tests, Build, Review and Deliver. The stage that is lit up is the one it is on. Click a step inside a stage to see what happened there in the Activity tab.
        </p>
        <ol className="space-y-2 text-sm">
          {STAGES.map(([name, text], i) => (
            <li key={name} className="flex gap-3">
              <span className="flex size-6 shrink-0 items-center justify-center rounded-full border text-xs">{i + 1}</span>
              <span><strong>{name}</strong>: {text}</span>
            </li>
          ))}
        </ol>
        <p className="text-sm text-muted-foreground">
          Under the stages, <strong>Changes</strong> is the work itself and <strong>Activity</strong> is what the selected step did. The other tabs (Reviews, CI, Supervision, All events) are detailed logs; you can ignore them unless you are curious.
        </p>
      </section>

      <section id="words" className="scroll-mt-16 space-y-3">
        <h2 className="text-lg font-semibold">Words you will see</h2>
        <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[12rem_1fr]">
          {GLOSSARY.map(([term, def]) => (
            <div key={term} className="contents">
              <dt className="font-medium">{term}</dt>
              <dd className="text-muted-foreground">{def}</dd>
            </div>
          ))}
        </dl>
      </section>
    </div>
  );
}
