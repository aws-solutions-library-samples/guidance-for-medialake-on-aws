# Runtime model drivers — the trusted registry

`registry.yaml` is the only place a runtime driver is declared. It is changed only by
pull request. Model packages (`extensions/models/<id>/<version>/manifest.yaml`), catalog
entries, admin imports and API requests **reference** a driver by
`{driver, driver_version, image_contract, architectures, config}`; nothing they carry can add a
driver, a config schema or a capability.

| File | What it is |
|---|---|
| `registry.yaml` | Every driver version: ID, semver, acceptance state, capability declaration, image contracts and, from `planned` on, the config schema path and the control adapter |
| `<id>/<major>.schema.json` | The driver's config JSON schema — the only definition of its knobs. Properties marked `placementOverridable` may be overridden per placement member |
| `<id>/acceptance.md` | The acceptance record, required for `accepted`; copy `acceptance.template.md` |
| `CONTRIBUTING.md` | How a new driver moves `future` → `planned` → `experimental` → `accepted`, who signs each step, and how to prove it with the driver SDK (`backend/tests/models/runtime/driver_sdk/`) |
| `CAPABILITY-POLICY.md` | Where the capability policy and its extension and exception process are |

The parser is `backend/src/models/runtime/driver_registry.py` (strict: an unknown key is an
error). The registry CI check is `backend/tests/models/runtime/test_registry_ci.py`; extlint
gate G21 validates every model package against this file.

## Acceptance states

| State | CI requires | What validation allows |
|---|---|---|
| `future` | ID, version and capability metadata only — no schema, adapters or image contracts | nothing: a manifest, profile or request naming it is refused (`DRIVER_NOT_ACCEPTED`) |
| `planned` | capabilities, image contracts and a valid config schema; adapters optional | repository manifests and profiles may reference it; enabling it on a location or installing on it is refused |
| `experimental` | the above plus a control adapter that imports as a `RuntimeDriver` (implementation, invocation, cleanup and quota/cost adapters, conformance) | install only when the deployment is nonprod (`environment` neither `prod` nor `production`, case-insensitive) **and** `models.runtime.experimental_drivers` names the driver |
| `accepted` | everything above plus `<id>/acceptance.md` with every template section filled and signed off | install in any deployment on a location that enables it |

Validation resolves the highest registered version inside a reference's range; the Deployment
records that exact version. An unknown ID is `DRIVER_UNKNOWN`; a range no registered version
satisfies is `DRIVER_VERSION_UNSATISFIED`; a state that does not allow the use is
`DRIVER_NOT_ACCEPTED`; a contract or architecture the driver does not declare, or one with no
matching image source in the package, is `IMAGE_CONTRACT_MISMATCH`; a `config` that fails the
driver's schema is `DRIVER_CONFIG_INVALID`. The capability policy
(`backend/src/models/runtime/capability_policy.py`) refuses a driver whose declared
capabilities do not meet a profile class with `DRIVER_CAPABILITY_REFUSED`.

## Current drivers

- `sagemaker-async` 1.0.0 — `accepted`; see `sagemaker-async/acceptance.md`.
  Its invocation adapter is `backend/src/models/infra/drivers/sagemaker-async.ts`.
- `lambda-container` 1.0.0 — `accepted`; see `lambda-container/acceptance.md`.
  Home lists it in every deployment, and single-home placement takes it with no flag. Its control adapter is `backend/src/models/runtime/drivers/lambda_container/`
  and its invocation adapter `backend/src/models/infra/drivers/lambda-container.ts`.
- `sagemaker-serverless` 0.0.0 — `future`, a metadata-only placeholder. It cannot be
  referenced, and the capability policy refuses it for every current profile class (no
  isolated network mode, no verified bundle delivery).

The test-only `fake-local` driver is registered only in
`backend/tests/models/runtime/fixtures/registry.yaml`, never here.

## Moving a driver to `accepted`

`CONTRIBUTING.md` has the full path. In short: one pull request that changes `acceptance:` in `registry.yaml` and adds `<id>/acceptance.md`
from `acceptance.template.md`, with every section filled — security review (including the
capability policy baseline), lifecycle and cleanup, conformance, contract tests, failure
injection, and a live install/invoke/upgrade/uninstall with its execution IDs — and a
reviewer's sign-off.
