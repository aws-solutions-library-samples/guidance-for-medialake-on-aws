---
type: Domain Topic
title: Agent skills
description: How skills and their immutable versions are created, imported, exported, owned and made available to agents and to the interface agent.
status: draft
owners:
- media-platform
sources:
- id: agents-skills-registry
  title: backend/src/agents/domain/skills_registry.py
  resource: ../../../backend/src/agents/domain/skills_registry.py
- id: agents-skill-md
  title: backend/src/agents/domain/skill_md.py
  resource: ../../../backend/src/agents/domain/skill_md.py
- id: agents-skill-provisioning
  title: backend/src/agents/domain/skill_provisioning.py
  resource: ../../../backend/src/agents/domain/skill_provisioning.py
- id: agents-update-availability
  title: backend/src/agents/domain/update_availability.py
  resource: ../../../backend/src/agents/domain/update_availability.py
- id: agents-registry-routes
  title: backend/src/agents/api/routes/registry.py
  resource: ../../../backend/src/agents/api/routes/registry.py
- id: agents-skill-routes
  title: backend/src/agents/api/routes/skills.py
  resource: ../../../backend/src/agents/api/routes/skills.py
- id: agents-update-availability-route
  title: backend/src/agents/api/routes/update_availability.py
  resource: ../../../backend/src/agents/api/routes/update_availability.py
---

# Agent skills

## Overview

A skill is a named body of instructions that an agent loads when the model needs it. A skill
version holds behaviour only. It never holds executable code. Versions are immutable. The
format follows the open Agent Skills specification: a `SKILL.md` file with front matter and
instructions, and optional text reference files.

## Rules and behaviour

### Ownership

A skill has an owner scope. The owner check gates create, edit and retire.

| Owner scope | Permission to create, edit and retire | Extra condition |
|---|---|---|
| `platform` | `platform.agents:manage` | None. |
| `tenant` | `skills:create`, `skills:edit` and `skills:delete` | None. |
| `team` | The same skill permission | The caller holds `agents:manage` or administers the team. The service asks the teams route only when the caller lacks `agents:manage`, and a failed lookup raises and never allows. |
| `user` | The same skill permission | The caller owns the skill. A tenant administrator may also retire it. |

Creating or editing a team skill or a user skill also needs the tenant switch for that owner
and kind, `teamSkillsAllowed` or `userSkillsAllowed` in the [policy](policy.md). A retire never
needs the switch, so a kept skill can always be removed. `skills:create` also edits.

A skill name is unique per owner among skills that are not retired, and `409 CONFLICT` with
`details.field` of `name` reports a clash. The name is fixed at creation.

A caller sees platform and tenant skills, a team skill when the caller belongs to the team, and
a user skill when the caller owns it. A caller with `agents:manage` sees every skill. A skill
the caller cannot see answers `404`. A skill is available for use only when it is `active`,
has a default version, is visible to the caller as an owner or member, and its owner switch is
on.

### Skill versions

`POST /agents/skills/{skillId}/versions` publishes the next version and emits
`SkillVersionPublished`. The version number is the count of existing versions plus 1. The body
carries either a `skillMd` document or the separate fields `description`, `instructions`,
`requestedToolIds`, `license`, `compatibility` and `metadata`, and optional `references`.

- A body that holds any of `code`, `handler`, `entrypoint` or `script` is refused.
- A `skillMd` whose name differs from the skill's name is refused.
- Each requested tool identifier must name a known tool.
- A retired skill takes no new versions.

The front matter rules for `SKILL.md`:

| Field | Rule |
|---|---|
| `name` | 1 to 64 lowercase letters, digits and single hyphens. |
| `description` | 1 to 1,024 characters. |
| `license` | At most 200 characters. |
| `compatibility` | At most 500 characters. |
| `metadata` | String values, at most 20 entries. |
| `allowed-tools` | Space-separated tool identifiers. They become `requestedToolIds`. |
| Instructions body | At most 65,536 characters. |
| References | At most 10 files, each at most 65,536 bytes (UTF-8), at most 200 KiB in total, each named `references/<name>.md` or `references/<name>.txt` one level deep. |

The `scripts/` and `assets/` folders are not accepted. A body above 500 lines or 5,000 tokens
is advised against but accepted.

`PATCH /agents/skills/{skillId}` sets the default version, which makes the skill `active` and
rewrites its read-only `requestedToolIds` and `description` from that version.
`GET /agents/skills/{skillId}/versions` lists versions newest first.
`GET /agents/skills/{skillId}/versions/{version}/skill-md` returns a version as
`{fileName: "SKILL.md", skillMd, references}`.

### Create and import

`POST /agents/skills` takes `ownerScope` and either `name` or `skillMd`. With `skillMd`, the
service creates the skill, publishes version 1 and makes it the default in one request, and
emits `SkillCreated`. Without it, the skill starts as a `draft` with no version. The request
needs an `Idempotency-Key` of 8 to 128 characters.

### Retire

`DELETE /agents/skills/{skillId}` retires the skill, emits `SkillDeleted` and removes the
skill's assignments in the same write. A retired skill is never used again. A repeat answers
`204`.

### Selectors and update availability

An agent version references a skill version by `{skill_id, version}`. An assignment of a skill
carries a selector. `track-latest` always runs the newest published version, so it cannot lag.
`pinned` holds one exact version. `POST /agents/skills/update-availability` takes a list of
`refs`, each with `skillId`, `selector` and `version`, and answers for each unique
`skillId@version` whether a pinned reference is behind the skill's default version. A
`track-latest` reference is current by construction. An unknown skill, or one the caller cannot
see, answers as a reference with no lineage and never as an error.

### Provisioning ceiling

A skill that arrives enabled through provisioning, such as the starter skill pack, is bound by
a closed set of scopes: `assets:read`, `assets:search`, `collections:read`, `pipelines:read`,
`prompts:read` and `models:invoke`. A skill that requires any other scope is refused, and the
service never trims its scopes. Imported skills arrive disabled.

### Interface-agent overlay

The interface agent has a per-tenant list of extra skill identifiers.
`GET /agents/interface-agent/overlay` returns `skillIds`, `updatedAt` and `updatedBy`.
`POST /agents/interface-agent/overlay` takes `addSkillIds` and `removeSkillIds`. Every added
identifier must exist in the registry, otherwise the request answers `400`. The service stores
the result as one record per tenant.

## Interfaces

| Route | Permission |
|---|---|
| `GET /agents/skills`, `GET /agents/skills/{skillId}`, `GET /agents/skills/{skillId}/versions`, the `skill-md` export | `agents:read` |
| `POST /agents/skills` | `skills:create` |
| `PATCH /agents/skills/{skillId}`, `POST /agents/skills/{skillId}/versions` | `skills:edit` |
| `DELETE /agents/skills/{skillId}` | `skills:delete` |
| `POST /agents/skills/update-availability` | `agents:read` |
| `GET /agents/interface-agent/overlay` | `agents:read` |
| `POST /agents/interface-agent/overlay` | `agents:deploy` |

`GET /agents/skills` filters by `ownerScope` and `teamId` and sorts by lower-cased name.

## Errors

| Code | Status | Raised when |
|---|---|---|
| `UNPROCESSABLE_ENTITY` | 422 | The body breaks a rule. `details.field` names the field. |
| `CONFLICT` | 409 | The owner already has a skill with this name. |
| `FORBIDDEN` | 403 | The caller fails the owner check. |
| `NOT_FOUND` | 404 | The skill or version does not exist, or the caller cannot see it. |

## Limits

| Limit | Value |
|---|---|
| Skill name | 64 characters |
| Skill description | 1,024 characters |
| Instructions | 65,536 characters |
| Reference files | 10, each 65,536 bytes, 200 KiB in total |
| Metadata entries | 20 |

## Related

- [Registry](registry.md)
- [Policy](policy.md)
- [Runs](runs.md)
