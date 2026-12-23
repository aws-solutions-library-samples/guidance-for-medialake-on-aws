---
type: Runbook
title: 'Runbook: Repository Make targets (observed behavior)'
description: Verified build, deployment, health, teardown, and knowledge-validation commands from the
  repository Makefile and scripts.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: makefile
  title: Makefile
  resource: ../../Makefile
- id: scripts-deploy-configure-py
  title: scripts/deploy-configure.py
  resource: ../../scripts/deploy-configure.py
- id: scripts-post-deploy-health-check-py
  title: scripts/post-deploy-health-check.py
  resource: ../../scripts/post-deploy-health-check.py
- id: scripts-check-deploy-completeness-py
  title: scripts/check-deploy-completeness.py
  resource: ../../scripts/check-deploy-completeness.py
id: runbook-operations
owners:
- media-platform
relationships:
- type: relates_to
  target: concept-infrastructure-architecture
  evidence: extracted
provenance:
  extracted:
  - make setup depends on install + install-hooks; install runs uv sync in infra and pnpm install in frontend.
  - install-hooks installs pre-commit/commit-msg/pre-push under .git/hooks, and warns that they are
    inert when core.hooksPath points elsewhere.
  - make build builds only frontend; make test runs infra, OpenSearch provisioner, layer/node scripts,
    frontend, shared-node and consumer conformance commands.
  - make deploy is exactly cdk deploy --all --concurrency 3 --require-approval never; it does not run
    completeness or health checks.
  inferred: []
---

# Runbook: Repository Make targets (observed behavior)

Run `make help` and inspect the Makefile before operational use; this page summarizes the recipes.

## Setup

```bash
make setup
```

Runs `make install` (Infra `uv sync --extra dev`; Frontend `pnpm install`) and `install-hooks`,
which installs the pre-commit framework's pre-commit, commit-msg and pre-push hooks under
`.git/hooks`. `install-hooks` warns that those hooks do not fire when `core.hooksPath` is set.
Use `pre-commit run --all-files` explicitly for the full configured suite, and run
`tools/knowledge/knowledge.sh check` before opening a pull request (see
[`README.md`](../README.md)).

`make deploy-configure` runs `scripts/deploy-configure.py` to generate deployment configuration.

## Development/build

```bash
make dev PROFILE=<profile>   # setup frontend env, pnpm install, pnpm dev
make build                   # frontend build only
make build-frontend          # frontend build target
```

`make build` is not a whole-monorepo build.

## Tests

```bash
make test
make test-contracts
```

`make test` runs, in order: Infra pytest, OpenSearch provisioner pytest, `layer-tests.sh`,
`node-suites.sh`, Frontend tests, `backend/src/shared-node` tests, then consumer conformance.
Do not call it exhaustive without checking whether an affected package/domain has an additional
suite. `make test-contracts` runs `contracts/scripts/validate-consumers.sh --all`.

`make test-core` runs the infra and provisioner, shared-node and contract-consumer suites on their
own. The per-area scripts under `scripts/ci/` run independent suites concurrently on the
machine's CPUs: `backend-domain-tests.sh` (all domains), `backend-domain-tests.sh assets me`
(just those; the own-package suites run only when named), `--shard I/N` for one shard, or
`--list [--shard I/N]` to see the assignment.

## Deploy

```bash
make venv                     # once: infra/.venv from infra/requirements.txt (pip)
make diff
make synth
make deploy PROFILE=<profile>
```

`cdk.json` runs the app as `python3 infra/app.py`, so `python3` must have `infra/requirements.txt`
installed. Make targets use an active virtualenv, else put `infra/.venv/bin` first on `PATH`;
`make deploy` refuses to start when the dependencies are missing. A plain
`cdk deploy --all -c environment=<env>` from an activated venv is equivalent.

The app prints the account, CLI region, synthesizer and source revision before it builds any
stack. `deployment_options.use_cli_credentials: true` in `deploy-config.yaml` deploys with the
caller's credentials instead of the CDK bootstrap roles (`CliCredentialsStackSynthesizer`); the
account still needs `cdk bootstrap` for its staging bucket and ECR repository.

`make deploy` requires the generated, gitignored `infra/deploy-config.yaml` (create it with `make deploy-configure` or from `infra/deploy-config.example.yaml`), then runs only:

```text
cdk deploy --all --concurrency 3 --require-approval never
```

It deliberately does **not** run post-deploy health or completeness checks. Run them separately:

```bash
make deploy-completeness-check PROFILE=<profile>
make post-deploy-check PROFILE=<profile> [STRICT=1]
```

`PROFILE=`, `profile=` and `AWS_PROFILE=` are all forwarded as `--profile`. The completeness
check prints the account it reads and exits 2 with "wrong account" when that is not the account
the stacks were synthesized for, rather than listing every stack as not deployed. The health
check looks in `environments.<env>.aws_region` from `deploy-config.yaml` unless `REGION=` is
passed.

`make deploy-auth ENV=<env>` and `make deploy-ui ENV=<env>` deploy only
`<prefix>-<env>-AuthStack` or `<prefix>-<env>-UIStack`, each with
`<prefix>-<env>-deployment-validation` so `/source/revision` records the deployed commit.

### Logging one function's events while debugging

There is no deployment-wide event-logging switch. To log the full event payloads of one Lambda,
set `POWERTOOLS_LOGGER_LOG_EVENT=true` on that function for the debugging session and remove it
afterwards. Events carry names, emails and request bodies, and redaction only scrubs
credential-shaped values, so never leave it on.

**A selective deploy records its source revision only with the validation stack.**
`/<prefix>/<env>/source/{branch,commit,revision}` are parameters of the
`<prefix>-<env>-deployment-validation` stack (`PreDeploymentValidationStack._create_source_parameters`
in `infra/stacks/pre_deployment_validation_stack.py`), which every other stack depends on. `make deploy`,
`make deploy-clean` and a `cdk deploy <stack>` without `--exclusively` deploy it first, so the
parameters name the deploy in flight. `cdk deploy --exclusively <stacks>` skips dependencies: list
`<prefix>-<env>-deployment-validation` among the stacks, or the recorded revision keeps naming the
previous deploy. Deploy from a clean, committed tree (`make deploy-clean` refuses a dirty one), or
the revision records `-dirty`.

## The tenant face switch

Face recognition and enrollment for a tenant follow its face switch (`persistent` by default,
`off`, `hour_only`), inside the deployment flags `faces.enabled` and
`faces.enrollment_enabled` (see the entities concept, "Face switch"). Read it with
`GET /entities/settings/faces` and set it with an identity holding `entities.evidence:attach`:

```bash
curl -s -X PUT "$API/v1/entities/settings/faces" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' --max-time 30 \
  -d '{"faces": "persistent", "faceRetentionDays": null, "identityReviewTeamId": null}'
```

`effective` in the answer is what every face route applies. A tenant that never stored the
switch reads as `persistent`, so a fresh environment and every new tenant get face work with no
API call; set `off` to opt a tenant out (an explicit `off` is kept). Setting a tenant from `persistent` to anything else
deletes its enrolled faces (`FacePurgeRequested`); the answer shows the new value at once and
the erasure worker finishes the deletion asynchronously, writing `FACEPURGE#{requested_at}`.

## Orphan Rekognition collections

A face collection whose id carries another deployment's resource prefix (for example
`<other-prefix>-t-<tenant>-<hash>`, left over from a deployment whose live prefix differs)
belongs to no deployment's registry, sweeper or teardown and is billed for any vectors it holds. Delete it only after every
check passes, and stop without deleting if any fails:

1. **Empty:** `aws rekognition describe-collection --collection-id <id> --no-cli-pager` shows
   `FaceCount` 0, and `aws rekognition list-faces --collection-id <id> --max-results 1` returns
   no faces.
2. **Not an active index:** `GET entities/platform/tenants/<tenant>/face-indexes` does not list
   it, and a paged `Scan` of `<prefix>-<env>-entities-control` with
   `begins_with(SK, 'FACECOLLECTION#<orphan prefix>')` over every PK returns nothing.
3. **Nothing references it:** no match in `infra/`, `backend/`, `extensions/`, `frontend/` or the
   deployment's SSM parameters; no live CloudFormation stack with the orphan prefix; and a paged
   `Scan` with `physical_id = :id OR contains(SK, :id)` on every table in
   `Deprovision.SERVICE_TABLE_NAMES` (`infra/constants/_deploy.py`), each result recorded.
4. **Delete:** `aws rekognition delete-collection --collection-id <id>`, then delete exactly the
   registry rows step 3 found (by full key), and confirm with `describe-collection`
   (`ResourceNotFoundException`).

### Self-hosted models after a deploy

A deploy installs no model, and a fresh deployment starts with an empty runtime table. After it:

1. Install the models the deployment needs, explicitly, from AI models → Self-hosted or the
   `/models/runtime` API. Importing a template that lists `model_requirements` shows what is
   missing; it installs nothing.
2. For a gated Hugging Face model, set the deployment's read-only Hub import token first
   (`PUT /models/runtime/hub-token`; see
   [Granting access to a gated Hugging Face model](runbook-hub-gated-models.md)).
3. Admin import of repositories outside the reviewed catalog is off unless the deploy config sets
   `models.huggingface.admin_import: true`.
4. GPU instance types differ by region: the install preview refuses one the region does not offer
   for SageMaker endpoints (for example `ml.g6e.xlarge` in eu-west-1). Deploy where the models you
   need can run.

Alarms, failed installs, token rotation and rollback are in
[Operating self-hosted runtime models](runbook-runtime-models.md).

## Destruction warning

`make destroy` clears cached SSM lookups and runs `cdk destroy --all --require-approval never`.
Treat it as destructive; production use requires explicit authorization and environment/profile
verification outside this Make target.

## Teardown behaviour that surprises people

`cdk destroy --all` deletes stacks in reverse dependency order, and `DeprovisionStack` depends on every
other stack, so it goes first: its sweeper removes runtime-created resources (pipeline and connector
EventsV2 subscribers, queues, rules) before the stacks that own the buses are touched. If the sweep
reports any failure it fails the `DeprovisionStack` delete; the delete stops there. Fix the cause and
run the destroy again (the sweep is idempotent). The failure message lists the failed resources first.

* **A failed sweep is what orphans the EventsV2 bus.** `DeleteEventBus` refuses while the bus has
  subscribers or event sources (`ResourceInUseException`, reported by CloudFormation as "subscribers
  that are not revoked"). The order that prevents this has two parts: every subscribing stack depends on
  `DataPlaneStack` (which owns the bus) in `infra/app.py`, checked by
  `infra/tests/test_eventsv2_teardown_order.py`; and the `DeprovisionStack` sweeper clears the
  runtime-created subscribers first. If the sweeper aborts partway — the gap this fix closed was an
  `AccessDenied` on `lambda:DeleteEventSourceMapping` for a mapping whose function was already gone,
  which IAM authorises against `*` rather than the function ARN — some subscribers stay on the bus, and
  a `DataPlaneStack` delete that then races ahead (or a harness force-delete after the failure) leaves
  the bus behind. The bus is listed only by the EventsV2 API (`eventbridgev2` in boto3), not by
  `aws events list-event-buses`. The teardown tool (`cicd/medialake-cleanup.yaml`) removes it in its
  orphan sweep, in the `EventBridge V2` task: for every bus named `<prefix>-...` it deletes the
  subscribers, then the event sources, then the bus, and a bus whose dependants cannot all be
  deleted is kept and reported as an error. Re-run the destroy after fixing the reported cause.
  `scripts/teardown-sweep-orphans.py --verify` counts the bus, and `--apply` deletes it by hand.
* **S3 Tables bucket.** The bucket can be deleted only after all its namespaces and tables are
  removed (S3 user guide, "Deleting a table bucket"), and the service has been seen to keep a bucket in a
  transitional state for a while after a delete. A redeploy started within minutes of a destroy can fail with a "transitional
  state because of a previous deletion attempt" conflict. Wait for the bucket to disappear
  (`aws s3tables list-table-buckets`) and deploy again; the name is deterministic by design
  (`<prefix>-<environment>-cold`) because the Athena catalog name is derived from it. The
  `teardown_start` sweep empties the bucket's tables and namespaces first, and the later hooks wait
  or block on a bucket still being deleted.

### Residue sweep: three hooks inside the custom resources

Both deploy-time custom resources also remove what an earlier deployment of the same prefix and
environment left behind (WAF web ACLs, CloudFront policies, ACM certificates, edge SSM parameters,
KMS aliases, the EventsV2 bus, S3 Tables and Vectors buckets, platform buckets, dead stacks). The code
is one shared package (`backend/src/deployment_residue`, a synth-time Lambda layer) and every name is
matched on the `<prefix>-<env>-` boundary, so another environment or prefix in the same account is
never touched. Nothing here runs from a script: it runs on every deploy path.

| Hook | Runs when | What it does |
|---|---|---|
| `teardown_start` | `DeprovisionStack` Delete, after the runtime sweeper, while every other stack is still live | Deletes tables and namespaces of the S3 Tables bucket and indexes of the vector bucket (both block CloudFormation's bucket delete) and empties the platform buckets whose stack template deletes them (`DeletionPolicy` Delete or absent, read from the live template; Retain buckets are never emptied). Buckets stay with CloudFormation. Dead stacks are deleted. |
| `teardown_end` | `PreDeploymentValidationStack` Delete, the last stack to go | Final sweep of what survived, including the us-east-1 edge classes. Best effort: it never fails the delete and reports in the custom resource data. |
| `deploy_start` | `PreDeploymentValidationStack` Create, after the log group cleanup | Removes residue of a failed or partial earlier attempt. It fails the deploy, with a message naming each resource and the remedy (at most 900 characters), when something cannot be removed without risking data. |

The `teardown_start` sweep uses an asynchronous provider: CloudFormation polls the residue Lambda
every 60 seconds until nothing is pending, for at most 50 minutes (below CloudFormation's one hour
custom resource limit). Each poll is a stateless re-scan, so emptying a huge bucket spans several 12
minute passes and a delete that is retried resumes where it stopped. A bucket with millions of keys at
the root is the slowest case; if the 50 minutes run out the delete fails with a message and the next
attempt continues. A blocker (an object delete that fails, for example) fails the delete with a short
message instead of waiting.

Left for you, by design: non-empty buckets and tables found at `deploy_start` (the deploy stops with
the name and remedy rather than deleting data), KMS keys (scheduled for deletion with a 7 day window at
`teardown_end` only), a WAF web ACL still attached to a distribution, Route53 zones, and CDKToolkit.
A destroy that stops before the validation stack never runs `teardown_end`; the next deploy's
`deploy_start` removes that residue. `scripts/teardown-sweep-orphans.py` stays as the fallback for
deployments made by older versions that do not have these hooks.

`deploy_start` also stops for an IAM role or policy named for the deployment, and for any other
resource that carries the deployment's prefix tag. Three kinds of those are not leftovers and do
not stop a deploy:

- What the validation stack itself owns. Its roles and functions exist while the check runs.
- A resource CloudFormation deleted with its stack. The tag index lists a deleted resource for
  hours (a Cognito user pool for days). The check asks CloudFormation, which keeps a deleted
  stack's resource list for 90 days: `DELETE_COMPLETE` there means gone.
- A resource its stack's deletion left (`DELETE_SKIPPED` there, or its stack is older than those
  90 days), under a name CloudFormation generated. Two things leave one. The template keeps it:
  the API key HMAC secret and the models end-user salt are `RemovalPolicy.RETAIN`, so every
  teardown leaves them. Or a forced delete skipped it: a teardown that retries a `DELETE_FAILED`
  stack with `RetainResources` leaves what would not go, as an orphan it will never remove. Both
  are written to the check's log ("Residue sweep notes") and neither is removed. One that holds
  a name the new deployment would ask for still stops the deploy.

A tagged resource with no CloudFormation stack tag (an SQS queue, anything a pipeline made at run
time) still stops the deploy until it is gone from the tag index.

## Related

* [Operating self-hosted runtime models](runbook-runtime-models.md)

* relates to [Infrastructure Architecture (Observed CDK Graph)](../concepts/infrastructure-architecture.md)
