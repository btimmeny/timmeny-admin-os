# .sdlc — Admin OS engineering documentation

This folder holds the living system architecture and the per-feature architecture for Timmeny Admin OS.

```text
.sdlc/
  architecture/            master system architecture, always kept current
    architecture.md        the one document that describes Admin OS as it is and as it is being built
    <supporting>.md        deeper documents architecture.md links to
  feature/
    01-<feature-name>/     one folder per feature, numbered in the order the features were designed
      <feature-name>.md    the feature's main document: outcome, scope, acceptance criteria, document index
      plan.md              how it is built, deployed and rolled out
      task.md              the task list the builder works through and checks off
      <supporting>.md      contracts, schemas, test matrices the main document links to
    02-<feature-name>/
    ...
```

## Rules

1. `architecture/architecture.md` is updated in the same PR as any change that alters a component, a boundary, a trust relationship, a data store, or an external integration.
2. Every feature gets its own numbered folder under `feature/` before code starts, with `<feature-name>.md`, `plan.md` and `task.md`. The folder holds the feature's architecture, contracts, and acceptance tests, so the builder works from the folder and nothing else.
3. A feature folder is never renumbered. A feature that is dropped keeps its number and says so in its `<feature-name>.md`.
4. Architecture Decision Records remain under `docs/adr/`. A feature folder may propose a decision; it becomes an ADR when Brian accepts it.
5. Tests, examples, and fixtures in these documents use synthetic records only.

## Features

| # | Feature | Status |
|---|---|---|
| 01 | [Agent API contract](./feature/01-agent-api-contract/agent-api-contract.md) | Specified (revised after Hamilton and Becket review), ready to build |
