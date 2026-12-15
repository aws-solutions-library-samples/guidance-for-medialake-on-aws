---
type: Domain Topic
title: Nodes catalog seeding
description: How the catalog seeder loads shipped nodes, presets, blocks and retirements into the
  Nodes service, when it runs, and what fails a deploy.
status: draft
owners:
- media-platform
sources:
- id: nodes-seed-logic
  title: backend/src/nodes/workers/seed_catalog/logic.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/logic.py
- id: nodes-seed-handler
  title: backend/src/nodes/workers/seed_catalog/handler.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/handler.py
- id: nodes-seed-presets
  title: backend/src/nodes/workers/seed_catalog/preset_seeding.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/preset_seeding.py
- id: nodes-seed-blocks
  title: backend/src/nodes/workers/seed_catalog/block_seeding.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/block_seeding.py
- id: nodes-seed-locales
  title: backend/src/nodes/workers/seed_catalog/locale_files.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/locale_files.py
- id: nodes-repositories
  title: backend/src/nodes/infra/repositories.py
  resource: ../../../backend/src/nodes/infra/repositories.py
- id: nodes-stack
  title: infra/stacks/nodes_service_stack.py
  resource: ../../../infra/stacks/nodes_service_stack.py
- id: nodes-construct
  title: infra/constructs/domain/nodes_service.py
  resource: ../../../infra/constructs/domain/nodes_service.py
- id: nodes-extensions
  title: extensions/nodes
  resource: ../../../extensions/nodes
- id: nodes-retired
  title: extensions/nodes/retired.yaml
  resource: ../../../extensions/nodes/retired.yaml
---

# Nodes catalog seeding

## Overview

The node catalog is content in the repository: each node under `extensions/nodes/` and each block
under `extensions/blocks/` is a directory of versions. The seeder loads that content into the
`nodes` table and the `nodes` search index on every deploy that changes it. It runs as a
CloudFormation custom resource, invoked on create and update, and does nothing on delete: node
data is retained.

## Rules and behaviour

### Inputs

| Input | Location | Used for |
|---|---|---|
| `node-manifest.json` | `extensions/nodes/{nodeId}/{version}/` | The version's definition. |
| `release.yaml` | The same directory | Provenance: release date, change kind, breaking flag, notes. Every version has one. |
| `presets/*.json` | The same directory | System presets of that version. |
| `locales/{locale}.json` | The same directory | Authored text by locale. A flat object from a text path to a string. |
| `README.md`, `README.{locale}.md` | `extensions/nodes/{nodeId}/` | The node's long-form documentation. |
| `retired.yaml` | `extensions/nodes/` | Node versions to retire. |
| `block-manifest.json`, `release.yaml`, `locales/*.json` | `extensions/blocks/{blockId}/{version}/` | Blocks. |

The seeder runs in a function with no YAML reader. At synthesis, the stack writes a `release.json`
beside each `release.yaml`, and a `retired.json` beside `retired.yaml`. These files are derived,
excluded from version control, and deleted when their YAML source is gone.

### Delivery to the seeder

- The stack uploads `extensions/nodes/` to the `artifacts` bucket under `nodes-content/nodes/`, and
  `extensions/blocks/` under `nodes-content/blocks/`, pruning objects that are absent from the source.
  Each prune stays under `nodes-content/`, and the deployment role is granted that prefix only. The
  node upload excludes `node_modules`, bytecode and build caches. The block upload has no
  exclusions.
- The seeder reads the bucket named by `NODES_CONTENT_BUCKET`, downloads both prefixes to its
  temporary storage, and scans the copy. When no bucket is configured it scans `extensions/nodes`
  and `extensions/blocks` relative to its working directory.
- The custom resource depends on the node content upload, so the node content is in the bucket
  before the seeder runs. The block upload has no dependency edge to the seeder.

### When the seeder runs

CloudFormation invokes the custom resource only when one of its properties changes. The properties
are the table name, the environment, the bucket, the prefix, a `ContentHash` and a manual
`Version`.

- `ContentHash` is the first 12 hexadecimal characters of a SHA-256 digest over every file the
  seeder reads: each node manifest, release record, preset file and locale file, each README and
  its translations, `retired.json`, and the block manifests, release records and locale files.
  An edit to any of them changes the hash and re-runs the seeder.
- The `Version` property is a manual switch. The seeder's code does not feed the hash, so a change
  to the seeder's write path that does not change catalog content runs only when `Version` is
  raised. The write path lives in the domain layer, which another stack builds, so the layer must
  be rebuilt before the raised `Version` can take effect.
- The seeder runs with a 15-minute timeout and 1,024 MB of memory, in the platform VPC.

### Run sequence

1. **Reset the index.** The seeder deletes the `nodes` search index so that the next writes
   rebuild it with the current document shape. A failure is logged and the run continues. The node
   palette search is empty from the reset until the nodes are indexed again.
2. **Find manifests.** It lists every `node-manifest.json` in sorted path order. When there are
   none, it returns the zero counts and does nothing else, including retirements and blocks.
3. **Process each manifest** (below). A failure of one manifest is logged and counted, and the run
   continues with the next. Missing artifacts and preset errors are collected instead of counted.
4. **Fail on collected errors.** After every manifest has been tried, the seeder raises one error
   that lists every node version with a missing artifact. When there is none, it raises one error
   that lists every failed preset. A raised error fails the custom resource and the deploy.
5. **Apply retirements.**
6. **Seed blocks.** A block error is collected and raised after all blocks are tried.
7. **Return** `created`, `updated`, `errors`, `presets_seeded` and `blocks_seeded`.

### Processing a node manifest

1. **Parse and strip.** The seeder removes the keys it computes itself (`artifact_path`,
   `code_package_digest`, `allow_reuse`, `readme_markdown`, `readme_translations`,
   `translations`, `released_at`, `release_notes`, `change_kind`, `breaking`) and validates the
   rest as a node version definition. The definition refuses unknown keys, so a misspelled key
   fails the manifest with its name.
2. **Resolve the artifact.** The seeder reads the SSM parameter
   `/{prefix}/{environment}/pipeline-nodes/{nodeId}/{version}/artifact-s3-key` and, when that is
   absent, `.../image-uri`. These parameters are written by the node build.
   - A manifest with a `build` block and no parameter fails with `MissingArtifactError`, naming the
     version. A declared but unbuilt version does not silently disappear.
   - A manifest without a `build` block has an empty artifact path.
3. **Read the text.** The seeder stamps the node README and its translations on the definition and
   loads the version's locale files. A locale file whose name is not `<locale>.json`, or whose
   content is not a flat object of strings, fails the manifest.
4. **Read the release record** from `release.json`, or `release.yaml` when running from a checkout.
   A version with neither fails the manifest.
5. **Check layers.** When the manifest declares layers, the seeder rejects a container-packaged
   node (one with an `image-uri` parameter), because a container function cannot attach layers. It
   reads the allowlist from `/{prefix}/{environment}/layers/node-attachable`, a comma-separated
   list. A missing allowlist parameter, or a name outside it, fails the manifest. The manifest
   model separately limits a node to 2 layers, requires layer names rather than ARNs, and rejects
   duplicates.
6. **Compute reuse identity.** `code_package_digest` is the `artifact-hash` parameter, normalized to
   `sha256:<hex>`, and is empty when the node has no artifact. `allow_reuse` is true only when the
   manifest sets `deterministic: true` and the execution pattern is not `agentcore`, `eventbridge`,
   `task_token` or `human_approval`.
7. **Write the version row.** The write is a conditional put. When the row exists, it is left as it
   is, except that the manifest-derived mirrors (`connections`, `parameters`, `config_schema`) are
   rewritten, so that the stored representation follows the manifest's derivations. Version
   content, release provenance and `created_at` stay as first written.
8. **Upsert the definition.** The put overwrites the definition with the manifest's title,
   summary, README, translations, icon, `latest_version`, execution pattern, compute, tags and
   connections, and with `deprecated` set to false and no deprecation message. A definition-level deprecation set
   through `PATCH /nodes/{nodeId}` is cleared the next time the seeder processes the node. The
   manifests run in sorted path order and the last one sets `latest_version`; the comparison of
   versions is lexicographic, so `1.9.0` is ordered after `1.10.0`.
9. **Index the node** in the `nodes` search index.
10. **Seed presets** (below).
11. **Publish events.** The seeder publishes `NodeCreated` when no definition existed before this
    manifest and `NodeUpdated` otherwise, each with `tenant_id` set to `SYSTEM` and
    `version_written` stating whether this run wrote the version row. It then publishes one event
    per preset it changed.

### Presets

A preset file is a JSON object with `preset_id`, `name`, `description`, `icon`, `tags`, `version`
(default `1.0.0`), `node_version_range`, `partial`, `configuration` and `deprecated`. The node id
and target node version come from the node manifest, never from the preset file.

- The seeder validates the configuration against the version's schema, with `required` checks lifted
  when `partial` is true. An invalid file raises `PresetSeedError` naming the file.
- The range defaults to `^{nodeVersion}`. The preset's creator is recorded as `medialake`.
- The version row is a conditional put. A new version is `seeded`, and the pointer moves forward.
  - When the version exists with identical `configuration`, the seeder refreshes the pointer's
    display metadata (name, description, icon, tags, range, `partial`, translations) if it differs.
    It keeps the pointer's latest version, creation time, deprecation and sunset. The `deprecated`
    flag in a preset file is one-directional: `true` retires the preset, and `false` leaves an
    operator's decision alone.
  - When the version exists with different `configuration`, the seeder raises `PresetSeedError`:
    published versions are immutable, so a change needs a new `version`.
- The seeder emits `NodePresetCreated` for each seeded preset and `NodePresetUpdated` for each
  refreshed pointer, with origin `system` and tenant `SYSTEM`. An unchanged preset emits nothing.
- Each preset's translations are its `presets.{presetId}.name` and `.description` keys of the node
  version's locale files; the node version's own translations exclude those keys.
- The search index is not written here. The preset indexer projects the table stream; see
  [presets](presets.md#the-index-projection).

### Retirement

`extensions/nodes/retired.yaml` lists node versions that call an API the platform does not serve.
Each entry names a node, its `versions`, a `replacement` and a `reason`. Released version
directories are never edited, so retirement is declared beside them.

- The seeder marks each listed version `deprecated`, sets `replaced_by` to the replacement, and
  sets `deprecation_message` to `Retired: {reason} Use {replacement} or later.`. It writes a row
  only when one of the three differs.
- A row that carries `replaced_by` and is absent from the list is cleared. A version deprecated in
  another way is left alone.
- The pass reads each node's versions once, and the node set is the nodes that have a manifest in
  the run.
- When `retired.json` is absent from the bundle, the pass changes nothing, because an absent file is
  not evidence that nothing is retired.
- The pass runs only after every manifest and preset succeeded.
- The extension lint (`make lint-extensions`) checks that every entry names shipped versions and a
  shipped replacement of the same major that is newer and not itself retired, and that the newest
  version of every published pipeline template neither pins a retired version nor declares a
  range that only retired versions satisfy.
- The Pipelines service excludes deprecated versions from range resolution, so a `~` range moves to
  the replacement patch, and pipeline validation refuses a pin to a retired version, naming the
  replacement. See [Pipelines](../pipelines/overview.md).

### Blocks

The seeder reads the newest version of each block, compared as semantic versions, and ignores older
version directories, which remain as release history.

- It validates the manifest as a system block and requires every member's node version to exist in
  the catalog the seeder has just written. A missing member fails that block.
- It derives the block's inputs and outputs from the members' catalog handles, attaches the locale
  files without the `release.notes` key, and takes `created_at` from the release record.
- The write overwrites the block's system pointer, so a renamed or re-described block refreshes on
  every run.
- Errors are collected across blocks and raised together.

## Interfaces

The seeder has no HTTP interface. Its inputs are the content bucket and the SSM parameters above.
Its outputs are rows in the `nodes` table, documents in the `nodes` index, and the events
`NodeCreated`, `NodeUpdated`, `NodePresetCreated` and `NodePresetUpdated`; see [events](events.md).
The seeder's function role has read and write access to the nodes table, read access to the content
bucket, permission to put events on the bus, and `ssm:GetParameter` on the artifact, image,
digest and layer allowlist parameters.

## Errors

| Failure | Effect |
|---|---|
| A manifest that does not parse or validate | Counted in `errors`; the run continues and the deploy succeeds. |
| A missing artifact for a version with a `build` block | Collected; the run fails after all manifests with the list. |
| An invalid preset, or a changed preset at an unchanged version | Collected; the run fails after all manifests with the list. |
| An invalid block, or a block that names a missing node version | Collected; the run fails after all blocks with the list. |
| A failed index reset | Logged; the run continues. |
| A suppressed event | Logged with the reason, usually an unset event bus name; the run continues. |

## Limits

| Limit | Value |
|---|---|
| Seeder timeout | 15 minutes |
| Seeder memory | 1,024 MB |
| Layers per node version | 2 |
| `ContentHash` length | 12 hexadecimal characters |

## Related

- [Catalog](catalog.md)
- [Presets](presets.md)
- [Blocks](blocks.md)
- [Events](events.md)
- [Pipelines](../pipelines/overview.md)
