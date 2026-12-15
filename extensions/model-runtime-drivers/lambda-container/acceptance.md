# Acceptance record — `lambda-container` `1.0.0`

## Security review

- Reviewer and date: Media Lake maintainers, 2026-11-11. The review covers network, IAM, credential and
  data flow, and the baseline capability policy.
- Capability policy baseline (`backend/src/models/runtime/capability_policy.py`): the
  driver declares `network.modes: [vpc-isolated-s3-only]`, `networkIsolation: false`,
  `accelerators: [none]`, `scaleToZero: true`, synchronous invocation only (6 MiB request,
  900 s), and images by private ECR digest with the bundle read at start (`registry.yaml`).
  Decision per class:
  - `package`: meets every baseline requirement (no general egress, image by digest, bundle
    digest verified at start, no accelerator needed). Accepted.
  - `hub-import`: the same baseline as `package` (`capability_policy.POLICY`), so the same
    result. Accepted.
  - `llm`: not accepted. The class needs async invocation, and this driver is sync only; the
    capability check refuses it (`capability_refusal` in the conformance suite).
- Security exception records referenced (`extensions/model-runtime-drivers/exceptions/`): none.
- IAM for the control adapter and the runtime resources it creates:
  - The deploy worker's Lambda grants are a separate managed policy
    (`lambda-container-worker`, CloudFormation-generated name). `CreateFunction` and
    `UpdateFunctionConfiguration` are scoped to `{prefix}-{env}-model-*` functions and carry
    `lambda:SubnetIds` and `lambda:SecurityGroupIds` (`ForAllValues:StringEquals` the three
    isolated model subnets and the model security group, with `Null=false`, so a function with
    no `VpcConfig` is refused). Create also requires the deployment and owner request tags and
    allows only the ownership tag keys.
  - Every call that changes an existing function (code, versions, alias, concurrency, delete)
    requires this deployment's ownership tags on it. Reads are scoped to the same names.
    `ListFunctions` and `GetAccountSettings` are on `*` because neither supports a resource.
  - `iam:PassRole` names only the shared execution role and requires
    `iam:PassedToService=lambda.amazonaws.com`.
  - Log groups: create and tag are scoped to `{prefix}-{env}-model-*` log groups with the
    request tags; retention and delete to the same names.
  - The shared execution role `{prefix}-{env}-modelctl-lambda-container-exec` has the S3 data
    contract the SageMaker role has (read `audio-models/*/async-input/*`,
    `executions/*`, `tenant/*/assets/*` and `models/*` bundles; write
    `audio-models/*/async-output/*` and `async-failure/*`), KMS through S3 only, its own log
    groups, `cloudwatch:PutMetricData`, and the VPC ENI actions every VPC function's role
    needs. It has no ECR, provider or Hub credential grant.
  - Image pull: the repository policy lets the `lambda.amazonaws.com` service principal call
    `BatchGetImage` and `GetDownloadUrlForLayer` only when `aws:SourceArn` is a
    `{prefix}-{env}-model-*` function in this account (`aws:SourceAccount`).
  - The permissions boundary stays under IAM's 6,144-character limit (tested against every
    concrete action a bounded role is granted).
- Credentials and data flow: the function and its execution role hold no provider or Hub
  credentials. Hub access happens only in the staging build (ephemeral per-run role); the
  function reads only the staged, digest-verified bundle (`MEDIALAKE_BUNDLE_URI`,
  `MEDIALAKE_BUNDLE_DIGEST`; `model_bundle.validate_bundle` runs before the handler serves).
  Results are written under `audio-models/<id>/async-output/` with the deployment's KMS key
  (live: `result.json` objects `aws:kms`, below).
- Network controls and startup verification, checked live on a test deployment:
  - every runtime function's `VpcConfig` names the three `ModelIsolatedSubnet{1,2,3}`
    subnets (one per Availability Zone) and the model security group (`<security-group-id>`);
  - the security group has no ingress; its only egress is TCP/443 to the regional S3 prefix
    list;
  - each model subnet's route table holds only the VPC-local route and the S3 prefix list
    through the S3 gateway endpoint (`<s3-gateway-endpoint-id>`), with no NAT or internet route;
  - that endpoint's policy allows S3 object, list and multipart actions only on the
    `modelctl-artifacts`, `runtime-data` and `derived` buckets;
  - the image repository policy lets `lambda.amazonaws.com` pull only for
    `function:<prefix>-<env>-model-*` in this account (`aws:SourceArn`, `aws:SourceAccount`).

## Lifecycle and cleanup

- Resource types and registration: `lambda_function` and `log_group`. The plan registers
  each in the runtime resource registry before its create call (`registry_before_create`
  in the conformance suite; the fake cloud fails a create with no row). Versions, the `live`
  alias and reserved concurrency belong to the function and are deleted with it.
- Cleanup order and probes: the function first, then its log group
  (`cleanup.CLEANUP_ORDER`). Each delete probes for the resource and deregisters the row
  only once the resource is verified gone. A function that is still present keeps its log
  group, so its logs are never deleted under it. The deprovision sweeper lists
  `{prefix}-{env}-model-*` functions and log groups.
- Upgrade behaviour: in place on the same function. The upgrade updates `$LATEST` (code, then
  configuration), publishes a version whose description is `"<version> <hash>"`, and moves
  `live` last. A failure before the alias moves leaves `live` on the old version and the
  Deployment `rolled_back` (`upgrade_failure_keeps_previous`). Published versions of the old
  serving version are deleted with the function.
- Drain behaviour: removal sets the table draining flag (routes stop), waits the 60 s
  descriptor TTL and then the in-flight bound (the function timeout, at most 900 s) before
  any delete (`drain_respects_ttl`).

## Conformance

- `backend/tests/models/runtime/driver_conformance/`: 60 passed, of which 14 are
  `lambda-container` with `LambdaFakeCloud` (every conformance check), including partial delete,
  crash/resume and image-contract refusal. Every check has a broken fake that fails it.
- Driver SDK (2026-11-17): the driver re-ran through
  `backend/tests/models/runtime/driver_sdk` (`run_conformance` over its harness) and passed
  all 16 checks, the 14 conformance properties plus the failure injection checks
  (`capacity_failure_recovers`, `stalled_delete_is_bounded`). Report:
  [`sdk-conformance.md`](sdk-conformance.md), produced by
  `driver_conformance/test_sdk_reports.py`, which fails CI if any check regresses.

## Contract tests

- Descriptor shape: `descriptor_shape` and `test_runtime_descriptor_fixture.py`.
- Invocation adapter outcomes: `invocation_outcomes` (accepted, not accepted, ambiguous) and
  `test_a_function_error_is_recorded_as_failed`.
- Models Service invocation adapter: `drivers-lambda-container.test.ts` (only the
  descriptor's `:live` alias is ever invoked; another driver, mode, alias or timeout is a
  wiring fault), `internal-lambda.test.ts` and the runtime fixture tests; the Models Service
  vitest suite passed 3768 at acceptance.

## Failure injection

- Concurrency throttling:
  - control plane: `test_every_control_call_retries_a_throttle_with_backoff` and
    `test_a_throttle_that_outlasts_the_retries_is_raised`;
  - invocation: a function at its reserved concurrency is a retryable `MODEL_UNAVAILABLE`
    with `blockingStatus: concurrency_throttled` (`drivers-lambda-container.test.ts`).
  - Live: with reserved concurrency set to 0 on the installed function, `Invoke` on its
    `:live` alias raised `TooManyRequestsException` (`ReservedFunctionConcurrentInvocationLimitExceeded`),
    the exception the adapter maps; concurrency was then restored.
  - Live, control plane: two packages sharing `onnx-audio-inference` 1.0.3 started two image
    builds at once and the second push was refused on the immutable tag. The fix reuses the
    content-addressed tag, and the retried builds both reused it. The failed run's
    `RecordFailure` also crashed on a missing staging result (no `s3:ListBucket`), fixed in
    the same change, and a later fix makes a build stuck past its deadline fail instead of
    waiting forever.
- Quota: `quota_refusal` and `test_quota_checks_a_reservation_against_the_unreserved_floor`.
- Timeout:
  - provisioning: `test_a_pending_function_defers_the_alias_and_sets_a_deadline`, and the
    reconcile job's `test_a_provisioning_deployment_past_its_deadline_fails_deadline_exceeded`;
  - invocation: Lambda's own timeout (`Sandbox.Timedout` on a 200, or the thrown form) is
    `MODEL_TIMEOUT`, and a handler crash (`Runtime.ExitError`) is an invocation failure, never
    a result (`drivers-lambda-container.test.ts`).
- Crash mid-provision and resume: `crash_resume` crashes before every mutation and resumes on a
  fresh driver; a function Lambda marks `Failed` after create is observed `failed` with
  Lambda's reason and still deletes cleanly
  (`test_a_function_that_ends_failed_is_observed_failed_and_deletes_cleanly`).
- Partial delete: `partial_delete_keeps_deploykey` (`cleanup_pending`, `DEPLOYKEY` kept until
  reconcile verifies).
- SDK failure injection: `capacity_failure_recovers` (no capacity anywhere leaves no
  orphan, and a new worker finishes the plan once capacity returns) and
  `stalled_delete_is_bounded` (deletes the platform accepts but never completes: delete returns
  within the fake clock's bound, claims nothing, keeps every registry row, and a retry
  finishes). Both pass (`sdk-conformance.md`).

## Live install, invoke, upgrade and uninstall

- Reference deployment and environment: a non-production test deployment, after a full
  `cdk destroy --all` (which also removed `OnnxRuntimeStack` and `IntentRouterStack`), an
  orphan sweep that read zero, and a fresh deploy of all 46 stacks. The runtime table then held only `LOCATION#home`. The lifecycle below ran after
  ModelRuntimeStack deploy 48, which carried this registry (`accepted`) and no
  `models.runtime.experimental_drivers`: neither the API nor the worker had the flag set, and
  `GET /models/runtime/drivers` reported `lambda-container 1.0.0 accepted`.
- Dev models: the ten dev models (seven audio models, DINOv2, the Qwen intent router and the
  Strands decider) were installed through placement previews onto `lambda-container` at home
  and reached ready, then served the Marengo, audio, video and search regressions.
- Install — `audio-stub-echo-serverless` 1.0.0, unflagged preview `applicable`, installation
  `<installation-id>`, Deployment `<deployment-id>`, Rollout `<rollout-id>`; ready in 62 s. Function
  `<prefix>-<env>-model-audio-stub-echo-server-<hash>` (arm64, 6144 MB, role
  `<prefix>-<env>-modelctl-lambda-container-exec`, log group `…-<hash>-logs`), version 1
  `1.0.0 <hash>` behind `live`.
- Invoke — request `<request-id>` on the descriptor's `:live` alias,
  executed version 1, wrote
  `audio-models/audio-stub-echo-serverless/async-output/<request-id>/result.json` (`aws:kms`)
  from the isolated subnet. Dev-model invocations through the Models Service: 13 jobs, all
  succeeded.
- Upgrade — to a test-only fixture 1.0.1 (memory 6144 → 3008 MB; never committed), preview
  `<preview-id>`, Rollout `<rollout-id>` completed in 32 s. The
  function then held versions 1 and 2, `live` on 2 (`1.0.1 <hash>`) at 3008 MB, and
  request `<request-id>` executed version 2.
- Uninstall — `DELETE /models/runtime/<installation-id>` at 20:55Z: the Deployment
  drained for the 60 s TTL plus the 900 s function timeout and was removed by reconcile
  (`deployment:draining`). Afterwards the function and its log group were gone, no registry
  row named either, no `DEPLOYKEY` remained, and the Model, Deployment and versions read
  `removed`. The sweeper's model categories (SageMaker,
  autoscaling, alarms, live platform model rows) all read zero.
- Reconcile: two on-demand runs probed every ready Deployment (11, then 10) with no error
  and reported no orphan.
- Log check: from 20:12Z (after the fixes and the failure replay) to 21:18Z, over 33 log
  groups including every model function and the Search API: 0 unexpected ERROR rows, 0
  token-shaped rows. The earlier window holds the 4 rows of the two image-race failures
  above.

## Reviewer sign-off

- Reviewer: Media Lake maintainers
- Date: 2026-11-11
- Decision: accepted. `lambda-container` 1.0.0 moves from `experimental` to `accepted` in the
  registry; home lists it in every deployment and single-home placement accepts it without
  `models.runtime.experimental_drivers`. A second home member is still `PLACEMENT_UNSUPPORTED`.
