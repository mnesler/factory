# Factory

This repository contains [NLSpecs](#terminology) to build Factory: a durable, self-steering, self-learning code factory. The lead spec is [code-factory-spec.md](./code-factory-spec.md) — a Python platform built on LangGraph, DBOS, PydanticAI, FastAPI, and a Next.js frontend, covering durable execution, tiered failure detection with re-steering, and a self-learning memory layer.

The remaining specs are carried over as prior art: Factory reuses their conceptual vocabulary (the node/edge graph model, the `Outcome` contract, goal gates, the coding-agent-loop backend interface, the unified LLM client interface) without implementing their hand-rolled engines directly. See [Section 10 of code-factory-spec.md](./code-factory-spec.md#10-relationship-to-attractor) for exactly what's reused versus replaced.

## Specs

- [Code Factory Platform Specification](./code-factory-spec.md) — start here
- [Attractor Specification](./attractor-spec.md) — origin of the graph/node/`Outcome` vocabulary
- [Coding Agent Loop Specification](./coding-agent-loop-spec.md) — backend interface for the `codergen` node type
- [Unified LLM Client Specification](./unified-llm-spec.md) — backend interface for LLM calls

## Building Factory

Supply the following prompt to a modern coding agent (Claude Code, Codex, OpenCode, Amp, Cursor, etc):

```
codeagent> Implement Factory as described by code-factory-spec.md in this repository.
```

## Terminology

- **NLSpec** (Natural Language Spec): a human-readable spec intended to be directly usable by coding agents to implement/validate behavior.
