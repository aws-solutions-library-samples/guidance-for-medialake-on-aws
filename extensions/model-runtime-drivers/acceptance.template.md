# Acceptance record — `<driver-id>` `<version>`

<!--
Copy to extensions/model-runtime-drivers/<driver-id>/acceptance.md in the pull request that
moves the driver to `accepted`. Every section below is required and the
registry CI check (backend/tests/models/runtime/test_registry_ci.py) fails an accepted driver
whose record is missing a section, still contains a `TODO` placeholder, or has no sign-off.
Replace every `TODO` with evidence: links to the pull request, pipeline jobs, test reports,
and the live run's execution IDs.
-->

## Security review

- Reviewer and date: TODO
- Capability policy baseline (`backend/src/models/runtime/capability_policy.py`):
  the requirement values reviewed for every current profile class, and the decision for this
  driver per class: TODO
- Security exception records referenced (`extensions/model-runtime-drivers/exceptions/`), each with
  its reviewer and expiry, or "none": TODO
- IAM for the control adapter and the runtime resources it creates (least privilege, the
  `{prefix}-{env}-` name scope): TODO
- Network controls and startup verification: TODO

## Lifecycle and cleanup

- Every runtime resource type the driver creates, its `ResourceType`, and the registration
  point (registered before or atomically with creation): TODO
- Cleanup adapter delete order and existence probes, and the `resource_sweeper` wiring: TODO
- Upgrade behaviour (in place or blue/green) and how a failed upgrade keeps the previous
  version: TODO
- Drain behaviour (route stop, TTL and in-flight bound): TODO

## Conformance

- Conformance suite run (`backend/tests/models/runtime/driver_conformance/`) against this
  driver with the fake cloud: job link and result: TODO

## Contract tests

- Descriptor shape, invocation adapter outcomes (accepted / not accepted / ambiguous),
  and the Models Service invocation adapter: job links and results: TODO

## Failure injection

- Capacity: TODO
- Quota: TODO
- Timeout: TODO
- Crash mid-provision and resume: TODO
- Partial delete (`cleanup_pending`, `DEPLOYKEY` kept): TODO

## Live install, invoke, upgrade and uninstall

- Reference deployment and environment: TODO
- Install — execution ID: TODO
- Invoke — execution / invocation IDs: TODO
- Upgrade — execution ID: TODO
- Uninstall — execution ID, and the registry showing no remaining rows: TODO

## Reviewer sign-off

- Reviewer: TODO
- Date: TODO
- Decision: TODO
