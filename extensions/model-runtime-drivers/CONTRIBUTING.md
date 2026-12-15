# Contributing a runtime driver

A runtime driver turns a reviewed model Version into serving resources on one platform, and
removes them again. `sagemaker-async` and `lambda-container` are the two in the registry today.
This guide is the path for a new one, from an idea to `accepted`.

Two rules hold at every step:

- `registry.yaml` is the only place a driver exists. Packages, catalog entries and API requests
  only reference it, so nothing a package author writes can add a driver or widen what one may
  do.
- Every state change is one pull request with the evidence for that state. CI checks the shape
  of each state; reviewers check the substance.

## The four states

| State | What it means | What the pull request adds | Who signs |
|---|---|---|---|
| `future` | An idea with known limits. Nothing may reference it | A registry entry with `id`, `version` and `capabilities` only (no schema, adapters or image contracts) | A Models maintainer |
| `planned` | The shape is agreed. Repository manifests may reference it; nothing installs on it | The config schema `<id>/1.schema.json`, `image_contracts` and the full `capabilities` | A Models maintainer and the security reviewer for the capability declaration |
| `experimental` | It runs, in nonprod only, on a location that opts in | The control adapter, the invocation adapter (or a reasoned pending entry), the fake cloud and harness, and a green conformance run | A Models maintainer and the driver's platform owner |
| `accepted` | It may run in any deployment, on any location that enables it | `<id>/acceptance.md` from `acceptance.template.md`, every section filled and signed off | The security reviewer and a Models maintainer who did not write the driver |

CI enforces each state's row in `README.md` ("Acceptance states") through
`backend/tests/models/runtime/test_registry_ci.py`, which runs in the backend domain suite on
every push to `main`. Run it locally before you open the pull request:

```bash
cd backend && /path/to/venv/bin/python -m pytest tests/models/runtime/test_registry_ci.py -q
```

`experimental` installs need both a nonprod deployment (`environment` neither `prod` nor
`production`) and the driver's ID in the `models.runtime.experimental_drivers` setting. A
driver never skips a state, and a version bump that changes the capability declaration goes
back through the security review.

## 1. `future`: declare the limits

Add the entry with what you know about the platform's limits, so the capability policy can
already refuse it:

```yaml
  - id: my-driver
    version: 0.0.0
    acceptance: future
    capabilities:
      invocation: {sync: true, async: false}
      accelerators: [none]
      network: {modes: [aws-managed], networkIsolation: false}
```

Pin the documented limits in a test, the way `test_capability_policy.py` does for
`sagemaker-serverless`, so a change in the platform's documentation is a deliberate edit and not
drift.

## 2. `planned`: the config schema and image contracts

- `<id>/1.schema.json` is the only definition of the driver's knobs. Keep it canonical
  JSON (CI checks it) and mark a property `placementOverridable` only when a placement member
  may change it.
- `image_contracts` names each contract and architecture the driver can run. A package whose
  images match none of them is refused `IMAGE_CONTRACT_MISMATCH`.
- `capabilities` is what the capability policy reads. Declare only what the platform
  guarantees; anything you claim here is what the security reviewer signs. If a profile class
  needs a requirement the driver cannot meet, see `CAPABILITY-POLICY.md`.

## 3. `experimental`: the adapters and the driver SDK

### The adapters

Implement `RuntimeDriver` (`backend/src/models/runtime/drivers/base.py`) under
`backend/src/models/runtime/drivers/<id>/` and point `control_adapter` at it. The interface
asks for:

- `validate` (schema, image contract, capability policy; no side effects), `plan` (deterministic,
  names inside `{prefix}-{env}-model-*`) and `provision` (idempotent; every resource registered
  before or atomically with its creation, AGENTS.md backend rule 17);
- `observe`, `build_descriptor`, `upgrade` (a failed upgrade keeps the previous version), `drain`
  (stop routes, wait the routing TTL, return the in-flight bound), `delete` (verify every
  resource is gone; never claim one that is not) and `probe`;
- the `invocation`, `cleanup` and `quota_cost` adapters.

The Models Service side is a TypeScript invocation adapter under
`backend/src/models/infra/drivers/<id>.ts`, named in `invocation_adapter`.

### The SDK

The driver SDK is `backend/tests/models/runtime/driver_sdk/`. It is test code and is never
packaged into a Lambda layer.

1. **A fake cloud.** Subclass `FakeCloudBase` as a `@dataclass(kw_only=True)` and model the
   platform API your driver calls, nothing more. In every mutating method, call
   `self._mutate()` first. In a create, call `self._require_row(type, name)`. Honor
   `fail_all_creates`, `fail_delete` (raise) and `stall_delete` (accept the call, keep the
   resource). Append `(op, name)` to `self.calls`, and wait only through `self.sleep`. Override
   `resource_names()`. If you validate requests against botocore's service models, as
   `sagemaker_fake_cloud.py` does, a wrong parameter fails in the test, not in production.
2. **A harness.** Subclass `ConformanceHarness` in
   `backend/tests/models/runtime/driver_conformance/<id>_harness.py`. With a `FakeCloudBase`
   you write only `new_cloud`, `driver`, `spec`, `break_deployment`, `lose_next_submit_answer`
   and `capability_refused_config` (plus `exhaust_quota` if your quota is not
   `endpoint_quota`). The driver under test must be what the registry dispatches to: use
   `import_control_adapter(entry)`.
3. **Register the harness** in `HARNESSES` in `driver_conformance/test_conformance.py`, and in
   `test_sdk_reports.py` once the driver is accepted.

The checks (`driver_sdk/checks.py`) are the acceptance properties plus the failure injection:

| Check | The driver must |
|---|---|
| `plan_determinism` | plan the same Deployment identically, inside its name scope, with distinct names per Deployment |
| `idempotent_provision` | create nothing on a repeated provision |
| `crash_resume` | finish from any crash point with a new worker, without duplicates |
| `registry_before_create` | register every resource before it exists |
| `descriptor_shape` | build the descriptor from observed state |
| `upgrade_failure_keeps_previous` | keep serving the previous version when an upgrade fails |
| `drain_respects_ttl` | stop routes, then wait the routing TTL |
| `delete_leaves_no_registry_row` | remove every resource and row, and be a no-op the second time |
| `partial_delete_keeps_deploykey` | report a resource it could not delete, so the Deployment stays `cleanup_pending` with its `DEPLOYKEY` |
| `probe_classification` | probe absent, ready, draining, deleted and broken correctly |
| `invocation_outcomes` | submit idempotently; a lost answer is `ambiguous` and resolvable; a deleted Deployment takes nothing |
| `quota_refusal` | refuse an exhausted quota in preflight without side effects |
| `capability_refusal` | refuse what the capability policy refuses |
| `image_contract_refusal` | refuse every undeclared image key |
| `capacity_failure_recovers` | leave no orphan when there is no capacity, and finish once capacity returns |
| `stalled_delete_is_bounded` | return in bounded time when deletes never complete, claim nothing, keep every row, and finish on retry |

`broken_fakes.py` holds a broken driver per check, which the check must fail. If you add a
check, add its broken fake in the same pull request.

Run your driver through the runner and keep the report for the acceptance record:

```bash
cd backend && DRIVER_SDK_REPORT_DIR=/tmp/sdk \
  /path/to/venv/bin/python -m pytest tests/models/runtime/driver_conformance -q
cat /tmp/sdk/my-driver.md
```

## 4. `accepted`: the acceptance record

Copy `acceptance.template.md` to `<id>/acceptance.md`. CI fails an accepted driver whose record
is missing a section, still holds `TODO`, or has no sign-off. The sections and what they need:

- **Security review**: the capability policy decision per profile class, any exception records
  with their expiry, the IAM of the control adapter and of what it creates (scoped to
  `{prefix}-{env}-`), and the network controls.
- **Lifecycle and cleanup**: every resource type and where it is registered, the cleanup order
  and existence probes, upgrade and drain behaviour.
- **Conformance**: the SDK report for this driver version (the table above, all passing) and the
  CI job that produced it.
- **Contract tests**: the descriptor, both invocation adapters and their outcomes.
- **Failure injection**: capacity, quota, timeout (the stalled delete), crash mid-provision and
  partial delete, each pointing at its check.
- **Live install, invoke, upgrade and uninstall** on the reference deployment, with execution
  IDs, ending with the registry showing no rows.
- **Reviewer sign-off**: a reviewer who did not write the driver, the date and the decision.

## Keeping a driver accepted

- A new driver version runs the SDK again; its record names the version it covers.
- A change to the capability declaration, the IAM it needs or the resources it creates needs
  the security reviewer again.
- A live gate that finds a driver bug adds a test that reproduces it in the fake cloud, as the
  the acceptance gate did for `sagemaker-async` (an in-progress endpoint, and its alarm tags).
