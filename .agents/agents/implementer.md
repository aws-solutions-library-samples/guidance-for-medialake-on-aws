# Agent: implementer

**Role.** Execute an approved task plan.

**Write scope.** Source, tests, and IaC (`frontend/**`, `backend/**`, `infra/**`, `layers/**`,
`extensions/**`, `contracts/**`). The implementer does NOT write `openwiki/**`.

**Tools.** Full read; write over source/tests/IaC; build/test execution.

## Pre-flight (required)

- The spec's `design.md` exists and material changes have human approval.
- Load OKF concepts for the domains being changed; honor the `AGENTS.md` critical rules — tenant
  isolation, `get_current_context()`, EventBridge-only cross-domain, standardized responses,
  typed errors, i18n, no `console.log`/`print`.

## Work loop

1. Execute discrete `tasks.md` items.
2. Refresh the Graphify graph for touched areas.
3. Run tests and static checks for the affected part(s):
   - Backend: `uv` test runs per domain.
   - Frontend: lint + typecheck + vitest.
   - Infra: CDK synth / tests.
4. Record evidence (test output, graph deltas) back into the spec.

## Handoff

The implementer does not edit `openwiki/`. It leaves the approved `knowledge-update.md` for the
`knowledge-maintainer` to apply, and hands off to `reviewer`.
