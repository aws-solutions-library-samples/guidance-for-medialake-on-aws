---
type: Domain Topic
title: Templates OMC Narrative Package and platform view upgrades
description: What the OMC Narrative Package installs, the screenplay, script alignment and EDL pipelines it instantiates, the platform entity pages that ship beside it, and how a deploy upgrades platform-scope resources.
status: draft
owners:
- media-platform
sources:
- id: omc-package-manifest
  title: extensions/templates/packages/omc-narrative-package/1.0.0/manifest.yaml
  resource: ../../../extensions/templates/packages/omc-narrative-package/1.0.0/manifest.yaml
- id: omc-package-readme
  title: extensions/templates/packages/omc-narrative-package/README.md
  resource: ../../../extensions/templates/packages/omc-narrative-package/README.md
- id: resolution
  title: backend/src/templates/domain/resolution.py
  resource: ../../../backend/src/templates/domain/resolution.py
- id: production-location-view
  title: extensions/templates/resources/entity-views/production-location-entity-view/1.0.0/body.json
  resource: ../../../extensions/templates/resources/entity-views/production-location-entity-view/1.0.0/body.json
---

# Templates OMC Narrative Package and platform view upgrades

## Overview

The `omc-narrative-package` template package is the MovieLabs OMC production model as an importable
unit. It installs the types and contracts that join features, scenes, shoot days, objects, wardrobe,
costumes and sets, a scene lane, a page for each type and four pipelines. The package is
whole-package-only, its activation is `none`, and it requires the capabilities `assets`, `schema`,
`entities` and `pipelines`. The narrative and identity types it builds on (`narrative-location`,
`character`, `production-location`, `person`) and `depicts` are seeded by the Schema service, so
nothing else has to be installed first. [Schema](../schema/narrative-types.md) describes the seeded
types.

## Rules and behaviour

### What the package installs

| Group | Resources |
|---|---|
| Entity types | `feature`, `narrative-scene`, `production-scene`, `shoot-day`, `narrative-object`, `narrative-wardrobe`, `production-object`, `costume`, `production-set` |
| Asset and lane schemas | `production-slate-schema` (the `production.slate` namespace), `scene-segment-schema` (the `structure.scenes` lane, with `placementMethod`) |
| Contracts | `realises`, `set-in`, `features-character`, `represents`, `uses-location`, `scheduled-on`, `captured-for`, `part-of-production`, `features-object`, `features-wardrobe`, `wardrobe-for`, `needed-by`, `uses-object`, `built-at` |
| Pages | One entity view for `feature`, `narrative-scene`, `production-scene`, `narrative-object`, `production-set` and `shoot-day` |
| Prompt | `screenplay-scene-segments` |
| Pipelines | `screenplay-import-pipeline`, `script-alignment-pipeline`, `script-alignment-vision-pipeline`, `edl-import-pipeline` |

`uses-location` targets the system `production-location` type, and `built-at` does too. A production
scene or a set therefore never links to a general `location`. `part-of-production` is shared with
`episodic-package` under the same logical id, so a tenant that imports both holds one copy. The
`scene-segment-schema` is shared with the episodic scene extraction suite in the same way, and a tenant
that already imported it is upgraded in place.

Each page and pipeline declares a dependency on the types and contracts it reads or writes, so the
import publishes those first. A pipeline instantiated before the narrative scene type is published
would import a script's characters and places and skip every scene.

### Pipelines

| Pipeline | Run form | Behaviour |
|---|---|---|
| `screenplay-import-pipeline` | A Fountain or Final Draft script asset | `screenplay-parse` writes the script's narrative graph through `POST` `/entities/import/omc`. |
| `script-alignment-pipeline` | A cut, with the script's asset id | `screenplay-parse`, then `script-align` places each scene on the cut's `audio.transcript` and snaps it to `video.shots`, then one write publishes the `structure.scenes` lane. Each span records its `placementMethod`. |
| `script-alignment-vision-pipeline` | The same as above | The alignment plus a TwelveLabs Pegasus picture pass for scenes with no dialogue: `analyze-video` submits the pass, `wait-for-async-job` waits and a collect step reads it. `script-align` then fills the gaps the dialogue leaves. It is a separate pipeline so a script is parsed before a paid pass starts. |
| `edl-import-pipeline` | A cut, with its EDL asset id, frame rate and optional start timecode | `edl-parse` replaces the cut's `DERIVED_FROM` edges with exactly the sources the EDL names, through the Asset Service's producer-owned sets ([Assets](../assets/identifiers.md)). It writes only asset relationships and depends on nothing else in the package. |

The Pegasus model resolves through the Models Service when the pipeline runs. Its default destination is
Amazon Bedrock, which needs no key. A `pegasus_model` that names the TwelveLabs platform needs that
provider onboarded, and without it the pipeline still installs and fails on its first run.
The node requirements are `screenplay-parse`, `script-align`, `edl-parse`, `analyze-video` and
`wait-for-async-job`.

### Platform pages

Some entity pages are platform views. They are authored into the `SYSTEM` partition and hydrated on
deploy:

- `character-entity-view` shows who portrayed the character, a map and linked cards of the places the
  character is based, assets, and the scenes the character appears in.
- `narrative-location-entity-view` shows a rail minimap, the depiction cards, a timeline of the
  depiction periods and the scenes set there.
- `production-location-entity-view` shows the story places the location stood in for, the production
  scenes, story scenes and shoot days reached through them, the sets built there and the production
  details.
- `location-entity-view` is the general place page: a map, the places within it, the people based
  there and the news coverage that mentions it. Every section sits in zone `a`, so the stacked zone
  grid forms one full-width column below the header.
- `person-entity-view` adds a `portrays` section, bound to `depicts` and narrowed to `character`
  counterparts, with the on-screen credit on each card.

A platform page can include sections for contracts that a package installs. The reader leaves out a
section whose contract the tenant does not publish.

### Platform-scope upgrades

A resource recorded with `scope=platform`, such as an entity view authored into the `SYSTEM` partition,
is read-only to every install and upgrade except the deploy's. `ResolutionInput.platform_deploy` in
`domain/resolution.py` is set by `InstallationPlanner._plan` from `Actor.system_installer`. It makes
`_resolve_one` treat the resource like any shared resource for the hydration installer: the resource
is upgraded within every other consumer's range and never downgraded. Every other caller gets
`PLATFORM_MANAGED` outside the range and `ADOPT` inside it.

## Errors

| Code | Condition |
|---|---|
| `PLATFORM_MANAGED` | A caller other than the deploy asks to move a platform-scope resource outside the installed range. |
| `ENTITYVIEW-019` | A page binds a contract the tenant's catalog does not publish. The package orders its imports so this does not occur. |

## Related

- [Overview](overview.md)
- [Hydration](hydration.md)
- [Imports](imports.md)
- [Catalog](catalog.md)
- [Entities narrative](../entities/narrative.md)
- [Schema narrative types](../schema/narrative-types.md)
