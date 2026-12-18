# .sdlc — Admin OS engineering documentation

This folder holds the living system architecture and the per-feature architecture for Timmeny Admin OS.

```text
.sdlc/
  architecture/            master system architecture, always kept current
    architecture.md        the one document that describes Admin OS as it is and as it is being built
    <supporting>.md        deeper documents architecture.md links to
  feature/
    01-<feature-name>/     one folder per feature, numbered in the order the features were designed
    02-<feature-name>/
    ...
```

## Rules

1. `architecture/architecture.md` is updated in the same PR as any change that alters a component, a boundary, a trust relationship, a data store, or an external integration.
2. Every feature gets its own numbered folder under `feature/` before code starts. The folder holds the feature's architecture, contracts, and acceptance tests, so the builder works from the folder and nothing else.
3. A feature folder is never renumbered. A feature that is dropped keeps its number and says so in its `README.md`.
4. Architecture Decision Records remain under `docs/adr/`. A feature folder may propose a decision; it becomes an ADR when Brian accepts it.
5. Tests, examples, and fixtures in these documents use synthetic records only.

## Features

| # | Feature | Status |
|---|---|---|
| 01 | [Agent API contract](./feature/01-agent-api-contract/README.md) | Specified, ready to build |
