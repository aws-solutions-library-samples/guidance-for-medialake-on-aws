---
type: Domain Topic
title: Templates publishing and authoring
description: How packages and standalone resources are published as immutable releases, and how internal templates are authored, versioned and retired.
status: draft
owners:
- media-platform
sources:
- id: publish-routes
  title: backend/src/templates/api/routes/publish.py
  resource: ../../../backend/src/templates/api/routes/publish.py
- id: authoring-routes
  title: backend/src/templates/api/routes/authoring.py
  resource: ../../../backend/src/templates/api/routes/authoring.py
- id: api-models
  title: backend/src/templates/api/models.py
  resource: ../../../backend/src/templates/api/models.py
- id: publisher
  title: backend/src/templates/infra/publisher.py
  resource: ../../../backend/src/templates/infra/publisher.py
- id: validation
  title: backend/src/templates/domain/validation.py
  resource: ../../../backend/src/templates/domain/validation.py
- id: compat
  title: backend/src/templates/domain/compat.py
  resource: ../../../backend/src/templates/domain/compat.py
- id: logical-id-stability
  title: backend/src/templates/domain/logical_id_stability.py
  resource: ../../../backend/src/templates/domain/logical_id_stability.py
- id: security-scan
  title: backend/src/templates/domain/security_scan.py
  resource: ../../../backend/src/templates/domain/security_scan.py
- id: rbac
  title: backend/src/templates/api/rbac.py
  resource: ../../../backend/src/templates/api/rbac.py
- id: artifact-store
  title: backend/src/templates/infra/artifact_store.py
  resource: ../../../backend/src/templates/infra/artifact_store.py
---

# Templates publishing and authoring

## Overview

Content enters the catalog in two ways. Shipped packages and standalone resources are published
by a service principal and become immutable releases in the `SYSTEM` partition. Internal
templates are authored in the API by tenant users or platform administrators and frozen into
immutable versions in the owner's partition.

## Rules and behaviour

### Publishing shipped content

`POST /templates/packages/publish` and `POST /templates/resources/publish` accept only the IAM
service principal: the caller must carry the authorizer's `principal_type` of `service`. A user
token is refused with `TEMPLATE-003`, whatever permissions it holds. The routes are the deploy
seeder's and CI's path; the seeder calls the same publish pipeline in process.

A publish request carries the source manifest, a `release` record and an optional `readmeMarkdown`.
The release record has `releasedAt` (a date), `changeKind` (`feature`, `fix`, `dependency-bump` or
`breaking`), `notes` (1 to 60,000 characters), `breaking`, and optional `supersedes`,
`sourceCommitSha` and `pinReason`. A package request also has `version`, `availableResources` and an optional top-level `sourceCommitSha`, which the route passes to the publisher.
A resource request has the body as `bodyB64`.

The `publisher` function takes an event with `action` (`publish_package` or `publish_resource`), `manifest` and
`release`. A package event also has `version` and `availableResources`, and a resource event has `bodyB64`. An
event with no `release` record, or with another `action`, raises `ValueError`.

The pipeline runs these steps in order and stops at the first failure:

1. Parse and validate the manifest (`TEMPLATE-004`; `TEMPLATE-015` for an invalid binding
   declaration). A manifest of the wrong kind for the route is `TEMPLATE-004`.
2. Check that a hydrated entry is fit to hydrate with nobody present: no bindings and no
   variable without a default (`TEMPLATE-004`).
3. For a standalone resource: check that each variable reference in the body is declared and each
   declaration is used, and that every `{{ref:X}}` in the body is declared by one of the
   resource's dependencies (`TEMPLATE-004`). A skill is also held to the provisioning scope
   ceiling.
4. For a package: reject duplicate logical ids (`TEMPLATE-005`), a cyclic dependency graph
   (`TEMPLATE-006`), an unresolvable version range (`TEMPLATE-007`), a missing referenced resource
   (`TEMPLATE-008`) and a kind mismatch between declaration and snapshot (`TEMPLATE-009`). More than
   100 resources is `TEMPLATE-004`. A release that drops or renames a logical id of the prior
   release without declaring the change is `TEMPLATE-029`.
5. Scan the content for credentials. A critical finding blocks the publish unless the manifest
   suppresses that finding with a recorded justification; applied suppressions are stored on the
   release and logged.
6. For a standalone resource: refuse a non-major release that breaks the public contract of its
   predecessor in the same major (`TEMPLATE-035`). An author can waive one derived change by its
   code, with a reason.
7. Write the body, manifest and checksums to the artifact store, then write the release record
   with a condition that it does not exist. Both stores refuse a rewrite (`TEMPLATE-010`).
8. Project the browse document and publish `PackagePublished` or `StandaloneResourcePublished`.

A republish of an existing root keeps the runtime-authored fields: publication state,
availability state and tenant targeting. Name, description, tags, counts and environment
requirements come from the manifest and are overwritten. `created_at` is kept.

A dependency of a standalone resource is stored as `target`, `type`, `version_range` and `ref`.
`ref` is the logical id the resource's body uses in `{{ref:<ref>}}` for that dependency. A package
publish adds the package's own logical ids to the declared refs, plus the refs of member
dependencies on resources the package does not ship. A member whose `ref` for another member
differs from the package's logical id for it is refused.

### Internal templates

An internal template is one resource of one kind, authored in the API. A caller needs
`templates:create` to create one, `templates:update` to edit or version it, `templates:delete`
to retire it and `templates:read` to read its versions.

| Operation | Behaviour |
|---|---|
| `POST /templates` | Creates a root and an empty draft. `domain` is a resource kind. `scope` is `tenant` or `platform`: `platform` selects the `PLATFORM` partition and needs `templates:admin`. The name must be unique within the owner partition and domain (`TEMPLATE-018`). The root records the authoring tenant separately from the owner partition. |
| `PUT /templates/{templateId}` | Updates metadata, and replaces the draft's `body`, `variables` or `nodeRequirements` when sent. The draft is the only mutable copy. A rename is not checked for uniqueness; only create raises `TEMPLATE-018`. |
| `POST /templates/{templateId}/versions` | Freezes the draft into a version. `version` must be valid SemVer (`TEMPLATE-004`); an existing version is refused (`TEMPLATE-019`). The body is written to the artifact store. `isBreaking` is derived, never accepted: a major above the highest published version is breaking. `changeKind` is `breaking` for a different major than the next lower version, `feature` for a different minor or a first version, otherwise `fix`. The root's `latest_version` moves to the highest version, not the latest write. |
| `DELETE /templates/{templateId}` | Soft deletes. The record and every version stay, so earlier imports still resolve their source. The projector drops the document from browse, reads answer `TEMPLATE-001`, and the plan loader refuses to import it. |
| `GET /templates/{templateId}/versions` | Lists versions newest first, in one page, with the variable surface derived by the planner. |
| `GET /templates/{templateId}/versions/{version}` | Returns one version (`TEMPLATE-002` when absent). |

A write checks the target partition. A tenant caller writes only its own partition. `PLATFORM`
needs `templates:admin`. `SYSTEM` is written only by a service. A tenant administrator has no
exception.

Authoring request limits: a name has 1 to 255 characters, a description at most 2,000, a category
at most 255, release notes at most 2,000. A variable declaration has `type` (default `string`),
`required`, `default`, `description`, `validation`, `enum` and `substituteInto` (`body` or
`display_name`). Extra keys are refused, so a misspelled constraint is an error and not dropped. A
variable with no default is required whatever `required` says. A node requirement has
`logicalNodeRef`, `nodeType`, a `versionRange` (default `*`) and integration bindings with `ref`,
`provider`, `authType`, `required` and `requiredScopes`.

## Errors

| Code | Status | Cause |
|---|---|---|
| `TEMPLATE-003` | 403 | A user called a publish route, or a write targets a partition the caller may not write. |
| `TEMPLATE-004` | 400 | Invalid manifest, version text, variable value, reference or hydration declaration. |
| `TEMPLATE-005` | 409 | Duplicate logical id in a package. |
| `TEMPLATE-006` | 422 | Dependency cycle. |
| `TEMPLATE-007` | 422 | A version range no release satisfies. |
| `TEMPLATE-008` | 409 | A referenced standalone resource is missing. |
| `TEMPLATE-009` | 400 | The snapshot does not match the declared kind or version. |
| `TEMPLATE-010` | 409 | The release or artifact already exists. |
| `TEMPLATE-015` | 400 | Invalid integration binding declaration. |
| `TEMPLATE-018` | 409 | Create finds an internal template with that name in the owner partition and domain. |
| `TEMPLATE-019` | 409 | The internal template version already exists. |
| `TEMPLATE-029` | 422 | A release drops or renames a logical id without declaring it. |
| `TEMPLATE-035` | 422 | A non-major release breaks the contract of its predecessor. |

## Limits

| Limit | Value |
|---|---|
| Resources in a package | 100 |
| Release notes of a publish | 60,000 characters |
| README of a publish | 200,000 characters |
| Release notes of an internal version | 2,000 characters |

## Related

- [Catalog](catalog.md)
- [Imports](imports.md)
- [Hydration](hydration.md)
- [Overview](overview.md)
