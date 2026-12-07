# CLAUDE.md — Media Lake

This file intentionally contains no rules of its own. It existed as a copy of `AGENTS.md` and had
drifted (stale constants paths, missing runtime-resource and test-cadence rules); it is now a
pointer so it can never drift again.

## Read these, in order

1. **`AGENTS.md`** — the canonical agent operating rules: critical frontend/backend/infra rules,
   runtime resource registration, test cadences (Tier 0/1/2), validation policy and commands,
   scope and change-safety rules, customer confidentiality. It takes precedence on conflicts.
2. **`openwiki/index.md`** — the code-verified knowledge base: platform concepts, per-
   service domain concepts (verified routes, events, tables, worker triggers, state machines),
   event contracts, and the operations runbook. `openwiki/` is
   the source of truth for all system knowledge; the legacy documentation trees were
   removed.

If `openwiki/` disagrees with any other prose about a system fact, `openwiki/` wins — report the
discrepancy rather than propagating it. Do not add rules or architecture descriptions to this
file; extend `AGENTS.md` (rules) or the relevant `openwiki/` concept (knowledge) instead.

## Commits and pull requests

See the section of the same name in [`AGENTS.md`](AGENTS.md) (canonical). In short: Conventional
Commit messages and pull request titles (`<type>(<scope>)!: <Summary>`), a one-line
`BREAKING CHANGE:` footer for breaking changes, the pull request template for descriptions, and
never tag or release by hand.

## Knowledge base — MANDATORY reading before changing code

See the section of the same name in [`AGENTS.md`](AGENTS.md) (canonical). In short: read
[`openwiki/index.md`](openwiki/index.md) and [`openwiki/quickstart.md`](openwiki/quickstart.md) before
changing code; keep both current; the code, not the docstring, is what gets documented.

<!-- OPENWIKI:START -->

## OpenWiki

@AGENTS.md

<!-- OPENWIKI:END -->
