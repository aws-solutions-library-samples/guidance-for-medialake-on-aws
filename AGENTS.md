# AGENTS.md — Media Lake

## Project Overview

> **Start here:** Read `openwiki/index.md` — the code-verified knowledge base (domain
> concepts with verified routes/events/tables/triggers, platform concepts and contracts).
>
> This file, `AGENTS.md`, is the canonical repository instruction file and takes precedence on conflicts.

Media Lake is a domain-oriented, event-driven media asset management platform with a themed glassmorphism UI. Four codebases:

- **Frontend** (`frontend/`): React 19 + TypeScript + Vite 7 + React Aria Components + Tailwind CSS 4
- **Backend** (`backend/`): domain Python Lambda service packages with domain-driven architecture; the authoritative domain list is `LambdaLayers.DOMAIN_LAYER_NAMES` in `infra/constants/_layers.py`
- **Infrastructure** (`infra/`): AWS CDK (Python), including hierarchical stacks, LambdaFactory, OpenSearchPlatform, and Neptune
- **Layers** (`layers/`): shared Lambda layers plus per-domain Lambda layers, built by CodeBuild; the authoritative list is `LambdaLayers.DOMAIN_LAYER_NAMES` in `infra/constants/_layers.py`

## Confidentiality

- Never put a real customer, partner or person's name, an AWS account id, or a deployment's
  identifiers (resource names, URLs, bucket names) in code, comments, tests, fixtures,
  documentation, resource labels, example payloads or filenames.
- Use role-based prose such as **the customer**, neutral fixture values such as
  **Example News** or `customer-live-channel`, and placeholders such as `<account-id>`,
  `<region>` and `<resource-prefix>-<environment>`.
- Fix what your change touches. This rule does not authorize repository-wide substitutions.
- Before committing, scan your diff for real names and identifiers.

## System knowledge lives in `openwiki/` — not here

This file is **operating rules only**. Everything descriptive about the system (architecture,
directory layout, stack DAG, routes, events, tables, worker triggers, naming, profiles) is
maintained as code-verified knowledge in `openwiki/` and MUST be read from there, not duplicated here:

| You need | Read |
|---|---|
| Entry point / what exists | `openwiki/index.md` |
| A service's routes, events, tables, workers, state machines | `openwiki/domains/<service>/concept.md` (deep-dive sections at the end) |
| Stack hierarchy, LambdaFactory, profiles, SSM contracts, FGAC, naming | `openwiki/concepts/infrastructure-architecture.md` |
| API envelope, middleware, error taxonomy | `openwiki/concepts/api-runtime.md` |
| Event envelope, constants registry, queue/DLQ policy, trigger taxonomy | `openwiki/concepts/event-driven-architecture.md` |
| DynamoDB key styles, GSIs, repositories, tenancy keys | `openwiki/concepts/persistence-projection-planes.md` + `openwiki/concepts/tenancy.md` |
| Frontend data layer, UI system, state, realtime | `openwiki/concepts/frontend-architecture.md` |
| Node authoring: lifecycle, errors, manifests, variables | `openwiki/concepts/node-middleware.md` |
| `shared_utilities` inventory | `openwiki/concepts/shared-utilities.md` |
| Event payload contracts | `openwiki/contracts/` (generated from `contracts/events/*.json`) |
| Deploy/teardown operations | `openwiki/runbooks/runbook-operations.md` |

If this file and `openwiki/` disagree on a system fact, `openwiki/` wins; report the discrepancy. Do not
re-add architecture prose, naming tables, or profile tables to this file — extend the relevant
OKF concept instead (validators: `tools/knowledge/validate_okf.py`, `check_source_refs.py`).

## Critical Rules

### Frontend

1. **i18n is mandatory.** All user-facing strings use `t()` via `useI18n` from `@/i18n`. Add both EN and FR together or the i18n sync validation will fail.
2. **No `console.log`.** Use `logger` from `@/utils/logger`.
3. **No raw `fetch`.** Use `api` from `@/shared/api` and `createResourceHooks`.
4. **No leading slash in API paths.** Use `api.get('teams/123')`, not `api.get('/teams/123')`.
5. **Use semantic color tokens only.** Do not hardcode palette colors.
6. **Use RAC primitives** from `@/shared/components/ui/primitives` or `@/config/design-system`. Do not import `@heroui/*` or `react-aria-components` directly.
7. **Use `surface-backdrop` / `surface-elevated-backdrop`** for glassmorphism, not raw `backdrop-blur-*`.
8. **Zustand stores:** export selector hooks and a single `useActions` hook, not the raw store.
9. **GPU-friendly animations only:** animate `transform`, `opacity`, or `filter`, not layout properties.
10. **Use error boundaries** around feature surfaces.
11. **React Compiler is enabled.** Do not add memoization primitives without a measured reason.
12. **Never hand-edit `routeTree.gen.ts`.**

### Backend

1. **Domain layer has no AWS imports.**
2. **Infra layer owns AWS adapters.**
3. **Handler entry is always `handler()` in `handler.py`.**
4. **One Lambda per root resource.**
5. **Use Pydantic for request validation.**
6. **No `print()` in Lambda code.** Use Powertools `logger`. Operator CLI scripts
   run via `__main__` (`*/migration/*.py`, `agents/seed_content_review.py`) may `print()`
   their human-readable report to stdout; they never run inside a Lambda.
7. **Use the `shared_utilities` layer** for middleware and common helpers.
8. **Use standardized response helpers.** Do not hand-build response dicts.
9. **Use `get_current_context()`** for tenant and user context. Do not parse the event manually.
10. **Cross-domain communication: events for facts, signed HTTP for questions.**
    - To announce something that happened, publish an EventBridge event with a schema in
      `contracts/events/` and its consumers in `contracts/consumers.json`.
    - When a request cannot finish without another domain's answer now (compile, validate,
      resolve, authorize), call that domain's API through the shared API Gateway
      (`shared_utilities.service_urls`), SigV4-signed with `X-Source-Service` and `X-Tenant-ID`,
      through `HttpClient` with a timeout and resilience helpers. Writes fail closed when the
      dependency is unreachable.
    - When the call originates from a user, carry that user with the signed `X-On-Behalf-Of-User`
      (and `X-On-Behalf-Of-Permissions`) headers, so the effective permissions are the service's
      ceiling intersected with the user's (`openwiki/concepts/authentication-authorization.md`).
    - Every such route needs a row in `backend/src/auth/custom_authorizer/route_permissions.py`, and
      the calling service needs the capability in its ceiling (`ApiStack._seed_service_registry`).
    - Never invoke another domain's Lambda directly, read or write its tables, buckets or
      bucket prefixes, or reference its stack. Where domains share a bucket (the runtime-data
      bucket: `executions/` and the other pipeline prefixes, `agent-runs/`, `models/`, `prompts/`,
      `webhooks/`), the boundary is the prefix: a domain's role holds a grant on its own
      prefix and never on `bucket/*`.
11. **DynamoDB tenant partitioning is mandatory.** Use tenant key helpers, never hand-concatenate keys.
12. **Business fields are `snake_case`; API JSON is `camelCase`.**
13. **Use `InternalModel` for domain entities and `BaseResponse` for API responses.**
14. **Raise typed HTTP errors.**
15. **Use `HttpClient` and resilience helpers** for outbound HTTP.
16. **Do not copy from `backend/src/_examples/`.**
17. **Every AWS resource created at RUNTIME must be registered for teardown.** If
    application code calls `create_function`, `create_queue`, `put_rule`,
    `create_role`, `create_schedule`, `create_secret`, `create_collection`,
    `create_index`, `put_metric_alarm`,
    `create_model`, `create_endpoint_config`, `create_endpoint`,
    `register_scalable_target`, `put_scaling_policy` or
    any other resource-creating API, it MUST record the result via
    `shared_utilities.runtime_registry.RuntimeResourceRegistry`. CloudFormation
    does not own those resources, so `cdk destroy` cannot delete them — the
    DeprovisionStack sweeper is the only thing that can, and it deletes only what
    was registered. See "Runtime resource registration" below.

### Runtime resource registration

This is not optional and it is enforced in CI by
`backend/tests/guardrails/test_runtime_resources_are_registered.py`, which fails
the build when a service creates a resource type it never registers.

**Why it is a hard rule.** An unregistered runtime resource does not merely leak.
Depending on the type it can:

- keep executing and costing money after the deployment is gone (schedules,
  EventBridge rules, Rekognition collections billed per stored face vector),
- **block `cdk destroy` outright** — an IAM role holding a
  CloudFormation-managed permissions boundary makes the boundary policy
  undeletable, and an S3 Vector index makes its CDK-owned vector bucket
  undeletable.

Registration is best-effort at the call site (a bookkeeping failure must never
fail the user's request), which is exactly why the omission has to be caught
statically instead of at runtime.

**How to register.** Reference implementation:
`backend/src/pipelines/workers/deploy_pipeline/handler.py::_register_runtime_resources`.

```python
from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

RuntimeResourceRegistry(table_name=MY_SERVICE_TABLE).register(
    tenant_id=ctx.tenant_id,
    service="myservice",
    resource_type=ResourceType.SQS_QUEUE,
    physical_id=queue_name,
    arn=queue_arn,
    parent_entity_id=entity_id,
    extra={"queue_url": queue_url},   # see below — some types REQUIRE extra
)
```

Deregister on the normal delete path so the sweeper does not later chase a
resource that is already gone.

**Three things that are easy to get wrong:**

1. **Some types cannot be deleted from `physical_id` alone** and REQUIRE `extra`.
   The sweeper raises rather than silently reporting success, so a missing field
   shows up as a failed sweep entry:
   - `eventbridge_rule` → `extra={"event_bus_name": ...}` for a rule on a custom
     bus. A bus-less `DeleteRule` addresses the *default* bus, returns
     `ResourceNotFoundException`, and the rule survives.
   - `vector_index` → `extra={"vector_bucket_name": ...}`
   - `scheduler_schedule` → `extra={"group_name": ...}` for a non-default group.
   - `autoscaling_target` → `extra={"service_namespace": ..., "resource_id": ...,
     "scalable_dimension": ...}` — a scalable target has no identity of its own.
   - SageMaker types (`sagemaker_model`, `sagemaker_endpoint_config`,
     `sagemaker_endpoint`) need only the name, but they are **deployment-wide**:
     register them with `register_platform(service="models", ...)`, which writes
     `tenant_id=PLATFORM` (`shared_utilities.reserved_tenants`), never a real
     tenant. An orphaned endpoint bills per instance-hour until someone notices.
2. **The service's table must be in `Deprovision.SERVICE_TABLE_NAMES`**
   (`infra/constants/_deploy.py`). The sweeper only scans tables in that list,
   and the DynamoDB grant is built from the same list — adding one without the
   other yields `AccessDenied` on the `Scan`.
3. **Physical names must start with `{resource_prefix}-{environment}-`.** The
   sweeper's IAM is scoped to that glob and the `cicd/medialake-cleanup.yaml`
   backstop matches on it. An unprefixed name is invisible to both.

**Legitimate exemptions** — recorded with a reason in the guardrail's
`EXEMPTIONS`, and only these three shapes qualify: CloudFormation owns the
lifecycle (a custom-resource handler); deleting the registered parent cascades to
the child (a log group's subscription filters, a state machine's versions and
aliases); or cross-account satellite provisioning, which the single-account
sweeper cannot reach and which is handled by
`config/workers/satellite_manager/decommission.py`.

### Infrastructure

1. **All constants belong in the `infra/constants/` package.**
2. **Use LambdaFactory** for all Lambda definitions.
3. **Preserve stack hierarchy.**
4. **No cross-domain stack dependencies.** Use EventBridge, or signed API calls resolved through
   SSM (Backend rule 10).
5. **Core/data/layer tiers can use direct references; runtime values go through SSM where appropriate.**
6. **Use `OpenSearchPlatform` for OpenSearch registration and FGAC.**
7. **DataPlaneStack owns stateful resources.**
8. **Use `Code.from_asset()` for Lambda source packaging.**
9. **Run `cdk synth` before `cdk deploy`.**
10. **Use `domain_layer=` when wiring domain layer packaging.**
11. **Respect layer build ordering: build layers, then synth, then deploy.**

## Key Patterns, Naming, Profiles — moved to OKF

The former inline pattern snippets, naming-convention table and Lambda-profile table were
point-in-time copies and have moved to their verified homes: response envelope and error shape in
`openwiki/concepts/api-runtime.md`; EventBridge envelope in `openwiki/concepts/event-driven-architecture.md`;
`createResourceHooks` in `openwiki/concepts/frontend-architecture.md`; domain-layer lookup, naming
(`{prefix}-{env}-{name}`) and the six Lambda profiles (`API`, `API_PARALLEL`, `BACKGROUND`,
`HEAVY`, `LONG_IO`, `LIGHT`) in `openwiki/concepts/infrastructure-architecture.md`.

## Repo-Specific Tools

| Script | Purpose |
|---|---|
| `scripts/setup-local.sh` | Full local environment setup |
| `scripts/setup-frontend-env.sh` | Pull frontend env vars from AWS SSM |
| `scripts/scaffold-domain-layer.sh` | Scaffold a new domain layer |
| `scripts/lint-lambda-packaging.py` | Validate Lambda packaging patterns |
| `scripts/generate-error-codes.py` | Generate error code catalog |
| `layers/scripts/build-all.sh` | Build all Lambda layers |
| `layers/scripts/trigger-build.sh` | Trigger a single layer build |
| `scripts/pre-commit/` | Custom pre-commit helpers |

## Engineering principles

The quality bar for every change (the Critical Rules above are the specific, enforced forms):

- A change builds and passes its tests before it is presented.
- Follow existing patterns; do not introduce a new library or paradigm without discussion.
  Prefer readability over cleverness; keep functions to one responsibility.
- Handle errors explicitly. Never swallow an exception; a read that fails must not be treated
  as "nothing there" by a writer.
- Least privilege: a Lambda gets only the permissions it uses. No secrets in code (SSM
  Parameter Store or Secrets Manager); validate input at every API boundary (Pydantic);
  parameterised data access, never string interpolation.
- Every list endpoint paginates, and every DynamoDB read that filters pages to the end (a
  `Limit` plus `FilterExpression` read is one page, not one item).
- Keep Lambda packages lean (cold starts); lazy-load frontend features.
- Comments explain **why**, not what. API changes ship their i18n strings (EN + FR);
  infrastructure changes are verified with `cdk synth`.

## Design workflow for material changes

Material changes — a new feature, an API / event / schema / package contract change,
authorization or tenant-isolation work, event-delivery semantics, a data migration, or
cross-service behaviour — follow a design-first pipeline rather than free-form editing:

```
scope → design → HUMAN APPROVAL → implement → update the knowledge base → review
```

- Write the design down before implementing. Maintainers keep design specs in their own
  source repository; outside contributors open an issue describing the problem and the
  proposed design instead.
- Record the evidence: the code paths you checked, and the OKF concepts and contracts the
  change touches.
- **Human approval is required before implementing** a material change to contracts,
  authorization, tenant isolation, event delivery, migrations or cross-service behaviour.
- When the code lands, fold the verified facts into the domain concept in the same change.
- Small refactors skip the design but still say, in the pull request description, which
  knowledge they affect.
- The role briefs for each step are in [`.agents/agents/`](.agents/agents/) (scoper, designer,
  implementer, knowledge-maintainer, reviewer).

## Agent Rules

### Scope

- Only modify files directly related to the task.
- Keep diffs minimal.
- Do not refactor unrelated code unless required for correctness.
- Do not broaden scope unless the task requires it or the user explicitly asks.

### Test scoping — three cadences, and the 15-minute one is rare

This is a hard rule, not a preference. Validation runs at **three** cadences, and
picking the wrong one is the most common way an agent wastes an hour:

| Tier | When | Command | Measured cost |
|---|---|---|---|
| **0 — per edit** | after every edit, constantly | `pnpm test:file <path>` or `pnpm test:dir src/features/<f>` | **3–5s** |
| **1 — per task** | a task is finished | `make test-scope` | **seconds to ~1 min** for a single-codebase task |
| **2 — major boundary only** | see the list below | `make test` | **~10–15 min** |

Tier 0 is where you should spend almost all of your time. Tier 1 is a handful of
runs per task. **Tier 2 should run once per feature, not once per task** — a
15-minute round trip is long enough that if you reach for it routinely, the loop
stops happening and you start guessing instead of measuring.

**A "major boundary" is:**

- every task in the feature is done,
- the next task moves to a different codebase (frontend → backend → infra),
- the change crosses a contract: `contracts/`, an EventBridge event shape, the API
  response envelope, a DynamoDB key pattern, or a layer's public surface,
- immediately before opening a pull request, or before a deploy.

Anything else is Tier 0 or Tier 1.

**Measured per-suite costs, so you can budget before you run something:**

| Suite | Cost |
|---|---|
| one frontend test file | ~5s |
| one frontend feature directory | ~3s |
| frontend, whole suite (380 files / 6154 tests) | ~2m 10s |
| one backend domain, via `backend-domain-tests.sh <domain>` | ~22–28s |
| `infra/tests/` (3360 tests) | **~3m 55s** — the single most expensive suite |
| Lambda layers | ~30s–2m |
| pipeline nodes | ~60s |

`infra/tests/` dominates. It is one suite and is not path-scoped, so an infra edit
costs ~4 minutes; that is the one place worth narrowing deliberately with
`INFRA_K='<expr>'` — accepting that an empty selection exits 5 and proves nothing.

Note: `./scripts/ci/backend-domain-tests.sh <domain>` also runs the custom
authorizer suite unconditionally and is still **faster** than a direct
`pytest tests/<domain>` (~22s vs ~55s, reproduced). Use the script; do not
hand-roll pytest to "skip" the authorizer.

**Tier 1 — `make test-scope`.** It maps your changed paths to the narrowest runner
that covers them and prints the plan before executing:

```bash
make test-scope              # suites affected by uncommitted work
make test-scope LIST=1       # print the plan, run nothing
make test-scope SINCE=main   # everything on this branch
make test-scope LINT=1       # also lint just the changed files
```

**Do NOT run these except at a Tier 2 boundary.** Each is a full-suite command:

| Not at Tier 0/1 | Use instead |
|---|---|
| `make test` | `make test-scope` |
| `make lint` | `make test-scope LINT=1` |
| `cd frontend && pnpm test` / `test:run` / `test:fast` / `test:full` | `pnpm test:dir src/features/<f>` |
| `cd frontend && pnpm check` / `check:fast` / `check:full` | `make test-scope LINT=1` |
| `./scripts/ci/backend-domain-tests.sh` (no args) | `./scripts/ci/backend-domain-tests.sh <domain>` |
| `./scripts/ci/node-suites.sh` (no args) | `./scripts/ci/node-suites.sh <node>` |
| `./scripts/ci/layer-tests.sh` (no args) | `./scripts/ci/layer-tests.sh <layer>` |
| `make test-infra` / `make test-layers` / `make test-nodes` (unfiltered) | the scoped forms above |
| `pnpm test:coverage`, `pnpm build` for reassurance | nothing — neither is a correctness signal |

**Narrowing by hand, when you know the target better than the mapper does:**

| You changed | Run |
|---|---|
| `frontend/src/features/<f>/**` | `cd frontend && pnpm test:dir src/features/<f>` |
| one frontend test file | `cd frontend && pnpm test:file <path>` |
| a frontend module and want its dependents | `cd frontend && pnpm test:related <path>` — **but see the caveat below** |
| `backend/src/<domain>/**` | `./scripts/ci/backend-domain-tests.sh <domain>` |
| `layers/<layer>/**` | `./scripts/ci/layer-tests.sh <layer>` |
| `extensions/nodes/<node>/**` | `./scripts/ci/node-suites.sh <node>` |
| `infra/**` | `cd infra && uv run --extra dev python -m pytest tests/ -q` (~4 min; `INFRA_K='<expr>'` narrows) |
| `contracts/**` | `bash contracts/scripts/validate-consumers.sh` |

**`pnpm test:related` degenerates on shared modules.** It walks the import graph,
so on a widely-imported file it selects nearly everything: measured,
`vitest related src/utils/logger.ts` ran **380 files / 6154 tests in 131s** — the
full suite with extra steps, at Tier 2 cost for a Tier 0 question. Prefer
`test:dir` with a path filter, which is bounded and predictable. Reach for
`test:related` only on a leaf module.

**What a scoped run does not prove.** `make test-scope` deliberately omits the
cross-cutting backend suites (`architecture`, `guardrails`, `properties`,
`shared`) unless they themselves changed — they exist to catch precisely the
coupling a narrow run cannot see. A green scoped run is evidence about your slice,
not about the repo. That is the whole reason Tier 2 exists at a boundary.

**Report what you actually ran.** State the tier and the command. Do not claim a
full run you did not do; if you could not run one, say so and say why.

### Visual regression and browser QA

The maintainers also run additional browser-level checks against a live deployment. They need
test identities and a seeded deployment, so they are not part of this tree; nothing in the
build or the unit suites depends on them.

### Validation policy

- Always prefer the smallest correct validation step.
- Use the repository’s default scripts first; they are intentionally the safer, agent-optimized versions.
- Do not jump straight to broad validation unless the change clearly warrants it.
- Run one heavy command at a time.
- Do not use watch mode unless explicitly requested.
- Do not use coverage unless explicitly requested.
- Do not use full interactive Storybook unless explicitly requested.
- **Scope every mid-task validation to the change** — see "Test scoping" above.

### Default commands

Use these commands by default in `frontend/`:

- Lint: `pnpm lint`
- Lint fix: `pnpm lint:fix`
- Typecheck: `pnpm typecheck`
- Test: `pnpm test`
- Faster broader tests when needed: `pnpm test:fast`
- Build: `pnpm build`
- Storybook dev: `pnpm storybook`
- Storybook build: `pnpm build-storybook`
- Combined validation: `pnpm check`
- Fast combined validation: `pnpm check:fast`

These default commands are the preferred path because they are already bounded and optimized for local agent use.

### Python lint and format — always through the pinned ruff

Never lint Python with a `ruff` on PATH. Ruff is pinned to one exact version in
`infra/pyproject.toml`, `backend/pyproject.toml` and the `ruff-pre-commit` rev in
`.pre-commit-config.yaml`, and CI runs that pinned version. A stale local binary
silently answers a different question.

Use one of these, which all resolve the pinned version:

- Whole repo, exactly what CI's `lint` job runs: `make lint`
- Infra only: `make lint-infra`
- A specific path: `cd infra && uv run --extra dev ruff check <path>` (or `cd backend`)
- Format: `make format`

If a lint finding appears in CI and not locally, assume the local invocation is wrong
before assuming CI is. Bump the three pins together or the job starts reporting
findings pre-commit never shows.

### Python tests — use the project's own runner, never a bare pytest

Every Python suite needs a specific working directory, venv and `PYTHONPATH`. Running
`pytest` from the repo root with a hand-built `PYTHONPATH` gives answers that look real
and are not — it is how a `cachetools` "dependency gap" and several "collection errors"
got reported during the persona merge when every one of those suites was green under its
real invocation.

| Suite | Command |
|---|---|
| **Only what you changed (use this while iterating)** | **`make test-scope`** |
| Infra | `make test-infra` |
| Backend, per domain (what CI gates on) | `./scripts/ci/backend-domain-tests.sh [domain...]` |
| Lambda layers | `make test-layers` |
| Pipeline nodes | `make test-nodes [NODES="map-items"]` |
| Frontend | `cd frontend && pnpm test` |
| Everything | `make test` |

Three of these run **one process per suite**, and that is load-bearing rather than a
performance choice — do not collapse them into a single `pytest` invocation:

- **Backend domains** import siblings flat (`from domain.models import ...`) because a
  Lambda unpacks each function at `/var/task` with no package nesting, so domains claim
  the same top-level module names and whichever imports first wins for the whole process.
  One run reports ~1085 failures where per-domain runs report ~0.
- **Pipeline nodes** have the same `handler` collision, and additionally every node's
  suite lives in a directory called `tests`, so all their `conftest.py` files claim the
  module name `tests.conftest`. `--import-mode=importlib` does not fix it, and the
  directory cannot be made a package because the version segment (`1.0.0`) is not a valid
  Python identifier.
- **Layers** each need a different layer source on `PYTHONPATH`.

`scripts/ci/backend-domain-tests.sh` and `scripts/ci/node-suites.sh` both carry a
`KNOWN_FAILING` ceiling that may shrink but never grow: a suite not on the list that
starts failing fails the pipeline, and a suite on the list that starts passing also fails
it, so the list cannot quietly rot. If you need to add to it, that is a decision to
explain, not a formality.

### Heavy or non-default commands

Treat any of the following as explicit escalation paths, not defaults:

- `pnpm lint:full`
- `pnpm typecheck:full`
- `pnpm test:full`
- `pnpm test:watch`
- `pnpm test:ui`
- `pnpm test:coverage`
- `pnpm build:full`
- `pnpm storybook:full`
- `pnpm build-storybook:full`
- raw broad commands such as `eslint .`, `tsc --noEmit`, or `vitest` without `run`

If a command ends in `:full`, `:watch`, `:ui`, or `:coverage`, assume it is non-default and use it only with a concrete reason.

### Validation ladder

While iterating, the ladder starts at rung 0 and you usually stay there:

0. `make test-scope` — only the suites your change touches (see "Test scoping")

Escalate to the full-suite rungs at a **major boundary** (feature complete,
codebase switch, contract change, pre-pull-request, pre-deploy) — not per task, not per edit:

1. `pnpm lint`
2. `pnpm test`
3. `pnpm typecheck`
4. `pnpm build`

For narrower confidence:
- use `pnpm test:fast` when test breadth matters more than strict isolation,
- use Storybook commands only for story or component rendering work,
- use broader commands only when config, routing, bundling, or integration boundaries changed.

### Targeted validation guidance

- UI-only or text/i18n changes: usually start with `pnpm lint`
- Component or behavior changes: `pnpm test:dir src/features/<feature>`, not `pnpm test`
- Type-shape or API contract changes: add `pnpm typecheck`
- Vite, routing, Storybook, or build config changes: add `pnpm build`
- Story files or Storybook config changes: use `pnpm storybook` or `pnpm build-storybook` only when relevant

### Avoid

Unless explicitly requested, do not:

- run full-repo validation just for reassurance,
- run a full suite when a scoped one covers the change (`make test-scope`),
- run multiple heavy validations in parallel,
- use watch mode,
- use coverage,
- invoke interactive UI tooling unnecessarily,
- replace optimized scripts with raw tool commands,
- depend on pre-commit as a substitute for targeted validation.

### When unsure

If the correct validation scope is unclear:

- choose the smaller relevant command first,
- explain why it is sufficient,
- ask before escalating to a broader or heavier command.

## Environment

- Node.js 24 via `.nvmrc`
- Python 3.13+
- pnpm for frontend
- uv for backend and infra
- Path aliases:
  - `@/*` → `frontend/src/*`
  - `@workflow/*` → `frontend/src/features/workflow-canvas/*`

## Change safety

- Never stash user changes.
- Never roll back unrelated uncommitted work.
- Never revert to the last commit unless the user explicitly asks.
- Preserve in-progress local work outside the requested scope.

## Delivery expectations

- Finish the requested change cleanly and minimally.
- Validate using the smallest sufficient command set.
- Do not commit or push unless the user explicitly asks; when you do, follow
  *Commits and pull requests* below.
- Do not bypass repo checks when they are relevant to the task.
- If a required check fails, fix the underlying issue rather than skipping it.

## Commits and pull requests

Full guide: [`CONTRIBUTING.md`](CONTRIBUTING.md). The rules an agent must follow:

**Commits** (only when the user asks you to commit):

- Conventional Commits: `<type>(<scope>)!: <Summary>`. Types: `feat fix perf refactor docs test
  style ci build chore revert`. Scope = the domain or package (`entities`, `search`,
  `node-middleware`, `canvas`, `infra`, `knowledge` …). Summary in the imperative, starting
  with a capital, no trailing period, under ~72 characters (`fix(audit): Give every audited
  event a tenant instead of dead-lettering it`).
- The body says **why** and what a reader of the code cannot see (the defect, how it was found,
  what was verified). Wrap at 72.
- A breaking change gets `!` after the type/scope **and** a one-line footer
  `BREAKING CHANGE: <what breaks> — <what to do instead>`. Keep that footer on one line.
- One logical change per commit. Keep generated-file refreshes (`openwiki` regions, OpenWiki
  claims) in the commit whose code change made them necessary.
- Never rewrite published history, never force-push a shared branch, never `--no-verify`.

**Pull requests:**

- The title follows the same Conventional Commit format and describes the change as a whole,
  in user-visible terms. It becomes the changelog line, so leave out internal planning ids and
  customer names.
- The description follows the pull request template: Summary (why, and what users or operators
  notice), Changes, Breaking changes (the single `BREAKING CHANGE:` line, or `None.`), and the
  tests you ran, with their tier and command.
- How an accepted pull request is merged and credited is in `CONTRIBUTING.md`.

**Releases** — never create tags or releases by hand; the maintainers' release tooling
publishes them.

## Knowledge base — MANDATORY reading before changing code

The knowledge base is one Open Knowledge Format (OKF v0.2) bundle, `openwiki/`. Read it **before**
editing and update it **with** any behavioural change. Run `tools/knowledge/knowledge.sh check`
before opening a pull request; it fails when the docs disagree with the code.

Start at [`openwiki/index.md`](openwiki/index.md) (or [`openwiki/quickstart.md`](openwiki/quickstart.md)
for the map). Domain concepts (`openwiki/domains/<domain>/concept.md`) carry AST-extracted route
tables, events, tables and hand-verified deep dives; `openwiki/contracts/` holds event schemas
with validated examples.

A concept's closing **`## Grounded claims`** section is maintained by
[OpenWiki](https://github.com/langchain-ai/openwiki) 0.7.1: each bullet is a Claim anchored to
`repo://path#Lstart-Lend` evidence, hashed in `openwiki/.claims/<same path>.json`. When you change
code under a cited range the claim goes stale and `knowledge.sh check` reports it; "update
OpenWiki for this repository" in an agent with the OpenWiki MCP integration (the `openwiki`
skill in `.agents/skills/openwiki`) re-authors it. Only pages with a sidecar carry claims; the
rest of the bundle is verified by the knowledge tooling. Brief for the model:
[`openwiki/INSTRUCTIONS.md`](openwiki/INSTRUCTIONS.md).

### Where documentation lives — one home

Durable knowledge has one home: `openwiki/`. Do not start a new prose tree anywhere else;
`knowledge.sh check` fails on Markdown outside the allowed homes.

| Content | Home |
|---|---|
| How the system behaves (routes, events, tables, workers, invariants) | `openwiki/domains/`, `openwiki/concepts/`, `openwiki/contracts/` |
| Operational procedures | `openwiki/runbooks/` |
| Architecture and flow diagrams (editable source plus SVG export, linked from README and concepts) | `openwiki/diagrams/` |
| Designs, specs, plans, decisions, reviews | maintained in the source repository; outside contributors propose them in an issue |
| Agent rules and contribution process | `AGENTS.md`, `CONTRIBUTING.md` |
| Docs that ship with code (stay beside it; OKF links to them) | `README.md` files, `frontend/user-guide/`, `extensions/**/AUTHORING.md`, `contracts/**`, release notes |

[`openwiki/indexes/documentation-map.md`](openwiki/indexes/documentation-map.md) lists every
co-located document (generated by `knowledge.sh refresh`).

### Skills and agent briefs

- Shared agent skills live in **`.agents/skills/`**: `medialake-pipeline-nodes`, `openwiki`,
  `playwright-cli`. Add new skills there, never per tool. Personal skills and editor settings
  (`.kiro/`, `.claude/`) belong in your home directory or stay untracked.
- Graphify (`tools/knowledge/graphify_extract.sh`) is supporting evidence only: use it to find
  candidate code paths, then read the source. Raw node IDs are not unique; treat only edges with
  a resolved target as structural evidence, and confirm runtime wiring (routes, rules, queues,
  state machines) in CDK and code.
- The source repository carries further maintainer skills (its review and release process, the
  knowledge-base gate, browser QA). Where they are present, follow them as well.

Rules that apply to both layers:

- Document what the **executable control flow** does. Cite the lines that execute the
  behaviour, never the docstring; if they disagree, the code wins and the discrepancy is noted.
- Never hand-edit generated regions (`<!-- generated:*:begin/end -->`), `openwiki/.claims`,
  `openwiki/.run.json`, or the OpenWiki-managed block below; regenerate or resubmit instead.
  Always commit `openwiki/.claims/*.json` with its page (a page without its claims breaks every
  OpenWiki update run); never commit `openwiki/.run.json`.
- Validation: `tools/knowledge/knowledge.sh check` runs every knowledge check (regeneration no-op,
  OKF validators, prose references, OpenWiki claims); `knowledge.sh refresh` regenerates the
  code-derived regions. Details in [`openwiki/README.md`](openwiki/README.md).

OpenWiki's own guidance follows (it maintains that block). One Media Lake rule takes precedence
over it: `openwiki/` is the system of record and "Knowledge base — MANDATORY reading before
changing code" above still applies, so `openwiki_search` / `openwiki_read` are a fast way into the
grounded claims and the `openwiki` concepts they cite, not a substitute for reading the concept.
The wiki is refreshed by the maintainers' tooling, not by a GitHub Actions workflow.

## Agent skills

The Matt Pocock engineering skills (`grill-me`, `grill-with-docs`, `domain-modeling`, `to-spec`,
`to-tickets`, `triage`, `wayfinder`, `implement`, `code-review`, …) read their per-repo
configuration from the files below. Media Lake's one-documentation-home rule applies to them:
the glossary and decision records live in `openwiki/`, not at the repo root or under `docs/`.

### Issue tracker

GitHub Issues on the public repository, via `gh`. See `.agents/agents/issue-tracker.md`.

### Triage labels

The five default labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`,
`wontfix`), as-is. See `.agents/agents/triage-labels.md`.

### Domain docs

Single-context. Glossary at `openwiki/GLOSSARY.md`. Decision records and specs are kept by the
maintainers in the source repository; outside contributors put a proposed design in an issue.
See `.agents/agents/domain.md`.

<!-- OPENWIKI:START -->

## OpenWiki

This repository has a generated `openwiki/` evidence index. It is optional just-in-time context, not required startup reading.

- Do not enumerate, preload, or search wikis at task start. Use retrieval when the user asks for it, when unfamiliar architecture or dependency behavior materially affects the task, or when source inspection leaves an important uncertainty. Stop once the question is grounded.
- When those conditions apply and OpenWiki retrieval tools are available, use `openwiki_search` for just-in-time context and `openwiki_read` for the relevant complete sections. If search returns `workspace_required`, ask which listed workspace to use and retry with its ID.
- Use `openwiki_list_workspaces` or `openwiki_list_wikis` when workspace membership itself needs to be discovered.
- If the retrieval tools are unavailable, read `openwiki/quickstart.md` and follow its links to the relevant pages.
- Treat source code and tests as authoritative. A brief's unknowns and review items are verification gaps, not automatic requirements.
- Prefer the narrowest quiet validation that proves the changed behavior. Preserve complete failure output.

The scheduled OpenWiki GitHub Actions workflow refreshes the repository wiki. Do not hand-edit generated OpenWiki pages unless explicitly asked; prefer updating source code/docs and letting OpenWiki regenerate.

<!-- OPENWIKI:END -->
