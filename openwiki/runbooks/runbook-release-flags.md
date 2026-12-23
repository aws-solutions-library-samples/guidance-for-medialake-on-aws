---
type: Runbook
title: 'Release flags: add, flip, remove'
description: How to add a release flag to the catalog, read it in a Python service and in the web app, flip it as a platform admin, release it by defaulting it to true, and remove it before its removeBy date.
status: stable
generated:
  by: agent/kiro
  at: '2026-12-19T20:55:00+00:00'
verified:
- by: process:code-review
  at: '2026-12-19T20:55:00+00:00'
sources:
- id: release-flags-catalog
  title: flags.json
  resource: ../../contracts/release-flags/flags.json
- id: release-flags-schema
  title: flags.schema.json
  resource: ../../contracts/release-flags/flags.schema.json
- id: release-flags-module
  title: release_flags.py
  resource: ../../layers/shared-utilities/python/shared_utilities/release_flags.py
- id: config-release-flags-route
  title: release_flags.py (Config routes)
  resource: ../../backend/src/config/api/routes/release_flags.py
- id: release-flags-layer-test
  title: test_release_flags.py
  resource: ../../layers/shared-utilities/tests/test_release_flags.py
provenance:
  extracted:
  - The catalog is contracts/release-flags/flags.json; RELEASE_FLAGS in shared_utilities/release_flags.py mirrors it and test_python_catalog_mirrors_the_json compares them.
  - test_no_flag_is_past_its_remove_by_date fails once today is past a flag's removeBy.
  - release_flag_enabled raises KeyError for a key outside the catalog and falls back to the catalog default for that key.
  - 'PATCH /config/release-flags takes a flags map of key to true, false or null; null removes the stored value; a key outside the catalog is a 400.'
  inferred:
  - The frontend half (the TypeScript catalog mirror, the typed hook, the admin screen) is described from the MR 2 contract and is verified by the frontend tests, not by the backend suites.
---
# Release flags: add, flip, remove

A release flag turns a whole feature on or off for every tenant. It lives for weeks and is
deleted once the feature is released. It is not a tenant setting and not a permission. The
platform has one list, [`contracts/release-flags/flags.json`](../../contracts/release-flags/flags.json),
and every other copy is checked against it by a test.

The value of a flag is, in order: the value a platform admin stored, then the catalog `default`.
A reader that cannot reach the Config service uses the last value it read, then the catalog
default. The fallback always comes from the catalog, never from the call site.

## Add a flag

1. Add an entry to `flags` in `contracts/release-flags/flags.json`:

   ```json
   {
     "key": "new-agents-ui",
     "default": false,
     "owner": "your-alias",
     "removeBy": "2027-03-31",
     "description": "The redesigned Agents screen."
   }
   ```

   `key` is kebab-case, at most 64 characters. A new flag ships `false`. `removeBy` is the
   date by which the flag and the old code path are gone. `description` is one sentence a
   platform admin reads on the Release flags screen. The file must validate against
   `flags.schema.json`.
2. Add the same flag, field for field, to both mirrors:
   - Python: `RELEASE_FLAGS` in
     [`shared_utilities/release_flags.py`](../../layers/shared-utilities/python/shared_utilities/release_flags.py)
     as a `ReleaseFlag(key=..., default=..., owner=..., remove_by=..., description=...)`.
   - TypeScript: `RELEASE_FLAGS` in the `catalog` module of the frontend release-flags feature.
   Keep the same order in all three. A parity test on each side fails when they differ.
3. Run `bash scripts/ci/layer-tests.sh shared-utilities` and the frontend release flag tests.

## Read a flag

In a Python service, once per process at module scope, then at the call:

```python
from shared_utilities.release_flags import (
    configure_release_flags,
    release_flag_enabled,
    signed_ofrep_fetch,
)

configure_release_flags(signed_ofrep_fetch())

if release_flag_enabled("new-agents-ui"):
    ...
```

`signed_ofrep_fetch` makes a SigV4-signed `POST /config/ofrep/v1/evaluate/flags` with a 5 second
timeout and returns nothing on any failure. It calls as `release-flags-reader`, the one identity
every function reads flags as, so the service names nothing. The answer is cached for 60
seconds, so a flip
reaches a running service within about a minute. A key that is not in the catalog raises
`KeyError` at the call, so a typo fails a test instead of reading as off. The Config service
reads its own row through its repository and does not call itself.

The signed call names a tenant in `X-Tenant-ID`, because the authorizer refuses a service call
that names none (401). A flag has one value for every tenant, so the tenant only places the
call. An API handler needs nothing more: the tenant is taken from the request being handled. A
worker with no request context (a queue or event consumer) passes its own:

```python
configure_release_flags(signed_ofrep_fetch(tenant_id=lambda: current_job.tenant_id))
```

With no tenant no call is made, the flag reads as its catalog default, and the service logs
`Release flag fetch skipped`. A refused call logs `Release flag fetch failed`.

### Before a service reads its first flag

A reader that cannot get the flag list answers each flag's default and tells its caller
nothing. A function needs three things to read a flag. The deploy gives the first two to every
Python function in a stack that deploys after the API, and an infra test
(`infra/tests/stacks/test_release_flag_readers.py`) fails when one is missing:

1. The API address, `PLATFORM_API_BASE_URL`. `LambdaFactory` hands it to each function it
   builds, and an Aspect to the rest (`infra/constructs/compute/platform_api_address.py`).
   Without it the reader logs an ERROR that names the variable and makes no call.
2. A role bound to `release-flags-reader`. Every role of those stacks carries it, and so do
   the search category roles and the Neptune roles. A role that is not bound gets 401. The
   identity holds no capability, and the authorizer refuses it on every route but the flag
   read.
3. A tenant to name: an API handler does by itself, a worker passes `tenant_id`. This one is
   the service's own to do.

Check the service live on a dev deployment by flipping the flag and watching it follow within
a minute. Three kinds of function still cannot read a flag:

- A function in a stack that deploys before the API (`ServiceIdentity.NO_RELEASE_FLAG_READERS`:
  the API, sign-in, core, data plane and build stacks). The address is a parameter the API
  stack writes, so those stacks cannot read it.
- Any function in a private deployment (`network.private_deployment`), unless its stack passes
  the address itself. A private API answers only inside the VPC, and `LambdaFactory` moves a
  function there when its stack passes the address.
- Code that is not Python or does not carry the shared-utilities layer: pipeline nodes,
  connector workers, agent runtimes, the TypeScript models service. The reader is Python.

After a deploy that changes a role's identities, the authorizer may answer that role from its
cache for up to 10 minutes.

### When reads fail

Every failed read is counted on the CloudWatch metric `MediaLake/ReleaseFlags` `ReadFailed`,
with a `Service` dimension. One slow answer is harmless: the reader keeps its last good values
and tries again after 5 seconds. The alarm `<prefix>-<environment>-release-flag-read-failed`
fires when there are more than 3 failed reads in each of two 5-minute periods in a row, and
goes to the platform alarm topic. To find the cause, read the metric by `Service`, then that
service's `Release flag fetch` log line.

In the web app, a screen reads a flag with the typed release flag hook (called with the flag
key), whose fallback is the catalog default. A flag that swaps whole screens, such as `spaces`,
is read once per page load instead (the latched hook), so a flip never changes a screen while
someone works. While the catalog is empty the web app registers no provider and makes no flag
request at all. With at least one flag (today: `spaces`) it asks the Config service once a
minute from every open tab.

The custom authorizer reads no release flags and must not import `release_flags`: it is bundled
alone.

## Flip a flag

A platform operator (`platform.config:update`) flips a flag on the Release flags admin screen,
or with the API:

```
PATCH /config/release-flags
{"flags": {"new-agents-ui": true}}
```

`true` and `false` store that value. `null` removes the stored value, which restores the catalog
default. A key that is not in the catalog is a 400 and nothing is written. A tenant admin's
`*:*` is refused with a 403. `GET /config/release-flags` lists every flag with its effective
value, its `reason` (`STATIC` for a stored value, `DEFAULT` otherwise) and its metadata.

Each change publishes one `ReleaseFlagChanged` event per key (`media-lake.config`), which the
audit service records. That event is the record of the flip, so a flip is never left without
one: if the event bus does not take the event (after two tries), the flag is put back to what it
was and the request answers 503 with the flag's name. Try again. In a request that changes
several flags, the ones whose event was taken stay changed. If the put-back itself fails the
answer is a 500 that names the flag, which is then changed but unrecorded.

### Example: the `spaces` flag

`spaces` (default off) swaps the whole web app: off is the console layout, on is Spaces (the
launcher, the Space screens and the Spaces layout). It hides and shows screens only; the
server's permission checks decide who may do what in both states.

1. Before turning it on, list the custom permission sets. With the flag on, a user whose set
   holds no `spaces.*:open` grant sees "no access" on console pages and no Space to open. Give
   those sets the grants they need first (the permission editor shows the "Space: Open" action
   with the flag off).
2. Turn it on: `PATCH /config/release-flags` with `{"flags": {"spaces": true}}`, or the
   Release flags screen. An answer of 503 means the flip was not saved: try again.
3. Who sees it when. The web app reads the flag once per page load and keeps a saved copy in
   the browser. The flag route itself is not cached (`Cache-Control: no-store`), and an open
   tab asks for a fresh copy every 60 seconds. So a user sees the flip on their next reload if
   their tab was open about a minute after the flip; otherwise on the second reload. Nothing
   changes in the middle of their work.
4. A user with no saved copy whose flag answer takes longer than 3 seconds gets a blank page
   for up to 3 seconds, then the console for that page load.
5. Turn it off the same way (`false`, or `null` to go back to the default). Users return to the
   console on the same reload rule. No deploy is needed either way.

## Release a flag

When the feature is ready for everyone, change `default` to `true` in all three places (the JSON
and both mirrors) and deploy. The feature is now on wherever no admin stored a value. Leave the
flag in place for one release so it can still be turned off, then remove it.

## Remove a flag

Before `removeBy`:

1. Delete the old code path and every `release_flag_enabled` and web hook call for the key.
2. Delete the entry from the JSON and from both mirrors.
3. Deploy. A value an admin stored for the deleted key is ignored, because a stored key outside
   the catalog is never read. It is removed from the `release_flags` map of the system settings
   row by the next `PATCH /config/release-flags` that changes any flag, so it cannot come back
   to life if the key is reused later.

The layer test `test_no_flag_is_past_its_remove_by_date` (and its TypeScript twin) fails once
today is past `removeBy`, so an overdue flag breaks the build rather than lingering.

## Related

- [Config platform settings](../domains/config/platform-settings.md) for the routes, the stored map and the event.
- [shared_utilities layer surface](../concepts/shared-utilities.md).
- `contracts/README.md`, section Release flags.
