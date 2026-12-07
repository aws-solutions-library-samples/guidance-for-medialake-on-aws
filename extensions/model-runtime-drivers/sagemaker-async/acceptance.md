# Acceptance record — `sagemaker-async` `1.0.0`

## Security review

- Reviewer and date: Media Lake maintainers, 2026-11-10. The review covers network, IAM, credential and
  data flow, and the baseline capability policy.
- Capability policy baseline (`backend/src/models/runtime/capability_policy.py`):
  the baseline is unchanged by this acceptance. The only profile class used live is `package`
  on `sagemaker-async`, which declares
  `network.modes: [vpc-isolated-s3-only]`, `networkIsolation: false`,
  `accelerators: [none, nvidia-gpu]` and `scaleToZero: true` in `registry.yaml`. Decision per
  class: `sagemaker-async` meets every baseline requirement (network-isolated,
  no-general-egress, image-by-digest, bundle-digest-verified, accelerator) for `package`,
  `hub-import` and `llm` (`llm` also needs async invocation), with and without `nvidia-gpu`,
  and no waiver. It is accepted for all three classes.
- Security exception records referenced (`extensions/model-runtime-drivers/exceptions/`): none.
- IAM for the control adapter and the runtime resources it creates:
  - The deploy worker's SageMaker create calls are scoped to `{prefix}-{env}-model-*` names, and
    its update and delete calls are conditioned on this deployment's resource tags. Because of
    that condition, a resource that was never created is AccessDenied rather than not found, so
    cleanup probes before deleting.
  - Application Auto Scaling checks the caller's permissions for the work it does on the
    caller's behalf, so the worker holds `sagemaker:UpdateEndpointWeightsAndCapacities` on this
    deployment's endpoints, and `cloudwatch:PutMetricAlarm`/`DeleteAlarms` on `*`. AWS evaluates
    those two without a resource; an ARN-scoped grant was refused live.
    `cloudwatch:TagResource` stays scoped to this deployment's alarms.
  - The runtime permissions boundary is tested against every concrete action a bounded role is
    granted. Its worst case is 6,103 of 6,144 characters.
  - The shared `modelctl-sagemaker-async-exec` role reaches S3 only on the model-artifact,
    pipeline I/O and derived-asset prefixes and holds no provider or Hub credentials.
- Credentials and data flow: the serving container and its execution role hold no provider or
  Hub credentials. Hub access happens only in the staging build, which reads the Hub import
  secret through an ephemeral per-run role; the container loads only the staged,
  digest-verified bundle. Async outputs and failures are written under the model's
  `audio-models/<id>/async-*` prefixes with the deployment's KMS key.
- Network controls and startup verification, checked live on a test deployment:
  - `CreateModel.VpcConfig` names the three `ModelIsolatedSubnet{1,2,3}` subnets
    (one per Availability Zone) and the model security group (`<security-group-id>`).
  - The security group has no ingress. Its only egress is TCP/443 to the regional S3 prefix
    list.
  - Each model subnet's route table holds only the VPC-local route and the S3 prefix list
    through the S3 gateway endpoint (`<s3-gateway-endpoint-id>`), with no NAT or internet route.
  - That endpoint's policy allows S3 object and multipart actions only on the
    `modelctl-artifacts`, `pipeline-data` and `derived` buckets.
  - The container runs with the offline environment (`HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`, `HF_DATASETS_OFFLINE`)
    and loads weights only from the staged bundle (`MEDIALAKE_BUNDLE_DIGEST`).

## Lifecycle and cleanup

- Resource types and registration: `sagemaker_model`, `sagemaker_endpoint_config`,
  `sagemaker_endpoint`, `autoscaling_target` (its scaling policies are deleted with it) and
  `cloudwatch_alarm`. Each one is registered in the runtime resource registry (`TENANT#PLATFORM`,
  `RESOURCE#models#…`) before its create call. The fake cloud's `enforce_registration` fails
  any create without a row, and the conformance suite's `registry_before_create` and
  crash/resume checks cover the same rule.
- Cleanup order and probes:
  - The delete order (`cleanup.CLEANUP_ORDER`) is alarms, the scaling target (its policies
    first), the endpoint, then endpoint configs and models.
  - Every delete probes existence first and deregisters the row only once the resource is
    verified gone. A config or model is never deleted while its endpoint remains.
  - The deprovision sweeper covers SageMaker and autoscaling resources, and
    `scripts/teardown-sweep-orphans.py --verify` reported zero in all 20 categories after
    a fresh teardown.
- Upgrade behaviour: blue/green on the same endpoint.
  - The upgrade creates a new model and endpoint config, then calls `UpdateEndpoint` with
    `RetainAllVariantProperties=true` unless the instance type changes.
  - On `IN_SERVICE` it compares `EndpointConfigName`. A SageMaker rollback leaves the
    Deployment on its old version with `UPGRADE_ROLLED_BACK` and restores scaling.
  - The old model and config are deleted after the drain window (routing TTL plus the
    invocation timeout). Pending cleanup accumulates across upgrades and is deleted on
    removal.
  - An upgrade provisions from the target version's driver config, and scaling resources
    converge to it.
- Drain behaviour: removal first sets the table draining flag (routes stop), waits the 60 s
  descriptor TTL, then waits the in-flight bound (`invocation_timeout_seconds`, 3600 s for
  MOSS) before any delete. Covered by
  `test_uninstall_waits_the_routing_ttl_and_the_in_flight_bound_before_any_delete`, and
  observed live: the second uninstall moved to `draining` with a deadline one hour out.

## Conformance

- `backend/tests/models/runtime/driver_conformance/`: 46 passed. Each registered driver
  (`sagemaker-async` with the fake cloud) runs every conformance check, and every check has a
  broken fake that fails it.
- Driver SDK (2026-11-17): the driver re-ran through
  `backend/tests/models/runtime/driver_sdk` (`run_conformance` over its harness) and passed
  all 16 checks, the 14 conformance properties plus the failure injection checks
  (`capacity_failure_recovers`, `stalled_delete_is_bounded`). Report:
  [`sdk-conformance.md`](sdk-conformance.md), produced by
  `driver_conformance/test_sdk_reports.py`, which fails CI if any check regresses.

## Contract tests

- Descriptor shape: `test_runtime_descriptor_fixture.py` pins the Python-stored
  descriptor against the TypeScript fixture
  (`backend/src/models/__tests__/fixtures/runtime-descriptor.sample.json`).
- Invocation adapter outcomes: `test_invocation_adapters_or_a_reasoned_pending_entry` and
  `test_invocation_outcomes_are_idempotent`.
- Models Service invocation adapter: `internal-sagemaker.test.ts` and `pinned-route.test.ts`
  in the Models Service vitest suite (3666 passed).
- Driver and worker suites: `test_sagemaker_async_driver.py`, `test_sagemaker_async_moto.py`
  and `workers/test_deploy_model_sagemaker.py`, 94 passed; the whole `tests/models` suite,
  902 passed.

## Failure injection

- Capacity: `test_capacity_failures_wait_for_capacity`,
  `test_capacity_failures_back_off_and_never_fail_before_the_rollout_deadline`,
  `test_observe_reports_a_capacity_failure_and_provision_retries_it` and
  `test_a_capacity_wait_past_the_rollout_deadline_is_cleaned_up_and_keeps_the_deploykey`.
- Quota: `test_preflight_reports_quota_and_unpriced` and
  `test_quota_is_unknown_without_a_usage_metric_or_when_unreadable`.
- Timeout: `test_the_provisioning_deadline_is_the_timeout_plus_30_minutes` and
  `test_an_upgrade_in_flight_at_the_rollout_deadline_finishes_and_the_rollout_aborts`.
- Crash mid-provision and resume: the conformance suite's crash/resume check crashes before
  every mutation and resumes on a fresh driver, requiring the same registry and resources as
  an uncrashed run. Live, a `CreateEndpointConfig` failure after `CreateModel` was retried to
  a clean provision (`test_retry_after_a_provision_that_failed_after_create_model_recreates_it`).
- Partial delete: `test_a_partial_delete_is_cleanup_pending_keeps_the_deploykey_and_reconcile_retries`
  and `test_a_partial_delete_keeps_the_uninstall_removing_until_reconcile_verifies`.
- SDK failure injection: `capacity_failure_recovers` (no capacity anywhere leaves no
  orphan, and a new worker finishes the plan once capacity returns) and
  `stalled_delete_is_bounded` (deletes the platform accepts but never completes: delete returns
  within the fake clock's bound, claims nothing, keeps every registry row, and a retry
  finishes). Both pass (`sdk-conformance.md`).

## Live install, invoke, upgrade and uninstall

- Reference deployment and environment: a non-production test deployment, after a full
  `cdk destroy --all`, orphan sweep (all 20 categories zero) and a fresh deploy of all 48
  stacks. The driver ran `experimental` behind `models.runtime.experimental_drivers`.
- Install — installation `<installation-id>`, Deployment `<deployment-id>`.
  - The first build execution failed on a Hub redirect host, which was then fixed. Build
    execution `<execution-id>` of `<prefix>-<env>-modelctl-build` succeeded.
  - `startBuild.sync` carried the ephemeral `ServiceRoleOverride` and `IdempotencyToken`.
  - Endpoint `<prefix>-<env>-model-moss-transcribe-diariz-<hash>` reached InService on
    `ml.g5.xlarge`, and Rollout `<rollout-id>` completed. Earlier rollouts aborted on defects
    that were fixed before acceptance.
- Invoke:
  - Template import job `<import-job-id>` (moss-transcription-diarization 1.0.3).
  - Pipeline execution `<execution-id>` SUCCEEDED.
  - Models Service job `<job-id>`, routed by the table descriptor to
    the Deployment, used inference `<inference-id>` under
    `audio-models/moss-transcribe-diarize-0-9b/async-*`.
  - Input was a 22.9 s two-voice clip. The result had 6 segments, 2 speakers and language
    `en`, from 6.1 s of compute.
  - Scale from zero: `HasBacklogWithoutCapacity` set off the wake alarm, the variant went
    from 0 to 1 instance, and it was InService in about 6 minutes.
- Upgrade — three live upgrades, 1.0.0 → 1.0.1 → 1.0.2 → 1.0.3, to test-only fixture
  packages that changed only `scale_in_idle_minutes` (5 → 10 → 15 → 20). The fixtures were
  never committed and were removed before the reinstall.
  - Three rollouts (`<rollout-id>`) completed, each with a new endpoint config.
  - The first two exposed that upgrades kept the install-time driver config. After that was
    fixed, the third set the idle alarm to 20 of 20 periods and the Deployment's
    `driver_config` to 20.
- Uninstall, reinstall and uninstall — the first uninstall of `<installation-id>`
  ran inside the drain window of the back-to-back upgrades and left three older models and
  endpoint configs with their registry rows.
  - That leak is fixed: pending cleanup now accumulates across upgrades. The leftovers were
    removed through the driver's own `delete_rows`, so each row was deregistered only once its
    resource was verified gone.
  - The reinstall got a new installation ID (`<installation-id>`) and reached ready
    in 8 minutes. Its uninstall drained for the 60 s TTL plus the 3600 s in-flight bound and
    was `removed` at 2026-11-10T03:37:21Z. Afterwards no SageMaker endpoint, config or model,
    scaling target, model alarm, registry row, `DEPLOYKEY` or `SOURCE` item remained, and
    `scripts/teardown-sweep-orphans.py --verify` read zero in every model category.
- Tenant deprovision: a test tenant (`<tenant-id>`) was deactivated and deleted with
  the triple confirmation. MOSS's status, versions, 17 runtime items and endpoint were
  unchanged.

## Reviewer sign-off

- Reviewer: Media Lake maintainers
- Date: 2026-11-10
- Decision: accepted. `sagemaker-async` 1.0.0 moves from `experimental` to `accepted` in the
  registry, and deployments no longer need `models.runtime.experimental_drivers` to use it.
