# Factory

This repository contains [NLSpecs](#terminology) to build Factory: a durable, self-steering, self-learning code factory. The lead spec is [code-factory-spec.md](./code-factory-spec.md) — a Python platform built on DBOS, PydanticAI, FastAPI, and a Next.js + shadcn/ui frontend, covering durable execution and workspace snapshots, a tamper-resistant completion gate, tiered failure detection with re-steering, and a self-learning memory layer.

The remaining specs are carried over as prior art: Factory reuses their conceptual vocabulary (the node/edge graph model, the `Outcome` contract, goal gates, edge selection, the coding-agent tool set) without implementing their hand-rolled engines directly. See [Section 14 of code-factory-spec.md](./code-factory-spec.md#14-relationship-to-prior-art-specs) for exactly what's reused versus replaced.

## Specs

- [Code Factory Platform Specification](./code-factory-spec.md) — start here
- [Attractor Specification](./attractor-spec.md) — origin of the graph/node/`Outcome` vocabulary
- [Coding Agent Loop Specification](./coding-agent-loop-spec.md) — tool set, truncation, and prompt layering reused by the `codergen` node
- [Unified LLM Client Specification](./unified-llm-spec.md) — replaced by PydanticAI; kept as a provider-quirks reference

## Building Factory

Supply the following prompt to a modern coding agent (Claude Code, Codex, OpenCode, Amp, Cursor, etc):

```
codeagent> Implement Phase 1 of Factory as described by code-factory-spec.md in this repository.
```

## Terminology

- **NLSpec** (Natural Language Spec): a human-readable spec intended to be directly usable by coding agents to implement/validate behavior.
