# Extensions — the versioning and release contract

Everything under `extensions/` is a **versioned artifact**: a node, a template
(standalone resource or package), a connector, an agent, or a shared image. This page is the
contract every one of them follows. The per-family pages say what is specific:

- [`extensions/nodes/AUTHORING.md`](nodes/AUTHORING.md) — pipeline nodes
- [`extensions/templates/AUTHORING.md`](templates/AUTHORING.md) — standalone resources and packages
- [`extensions/connectors/AUTHORING.md`](connectors/AUTHORING.md) — connectors
- [`extensions/agents/AUTHORING.md`](agents/AUTHORING.md) — agents
- [`extensions/images/AUTHORING.md`](images/AUTHORING.md) — shared container images (bases, serving images)
- [`extensions/spaces/AUTHORING.md`](spaces/AUTHORING.md) — Spaces (screen areas built from the Spaces SDK)

If you only remember one thing: **the version directory is the only declaration
site.** Nothing about a version lives in a central constant, a parallel registry,
or a hand-maintained schema. Every list that used to be maintained by hand is now
derived from the manifests, and `make lint` proves it.

## 1. Layout

```
extensions/<family>/<id>/
  README.md                      # what it is — living, one per artifact
  <version>/                     # bare semver (1.2.0), == the manifest's version
    release.yaml                 # when + why — immutable, one per version
    <manifest>                   # what it is, machine-readable — strict
    body.json | src/ | …         # the content
```

| Family | `<id>` dir | Manifest | Content |
|---|---|---|---|
| node | `extensions/nodes/<node_id>` | `node-manifest.json` | `src/` (or the version dir itself for compiled languages) |
| standalone resource | `extensions/templates/resources/<kind>s/<id>` | `manifest.yaml` | `body.json` / `body.md`, optional `prompt.json` |
| package | `extensions/templates/packages/<id>` | `manifest.yaml` | — (references resources) |
| connector | `extensions/connectors/<id>` | `template.yaml` | `src/`, `build.sh` |
| agent | `extensions/agents/<id>` | `agent-manifest.json` | `src/`, `Dockerfile` |
| image | `extensions/images/<image_id>` | `image-manifest.json` | `Dockerfile`, `src/` |
| model | `extensions/models/<model_id>` | `manifest.yaml` (`ModelPackage`) | — (pins weights; references an image and trusted runtime drivers) |
| space | `extensions/spaces/<id>` | `space-manifest.json` (`SpaceManifest`) | `src/index.tsx` (the Space's root component); copied into `frontend/src/spaces/<id>/` by the sync step, never edited there |
| space (Console) | `extensions/spaces/console` | `space-manifest.json` | `src/index.tsx` only sends `/s/console/` to `/`; the root routes it stands for are framed and gated by the shell, not copied from here |

`extensions/spaces/` also holds two files that are not artifacts: `first-party.yaml` (the committed list of
first-party Space ids; a customer Space with one of those ids is dropped by the sync step, with a warning)
and `space-manifest.schema.json` (generated from the model by `make gen-schemas`; the sync step validates
manifests against it). A Space's `scopes` are checked by gate G29.

**The sync step.** `frontend/scripts/sync-spaces.mjs` copies the highest version of each Space into
`frontend/src/spaces/<id>/` (generated, git-ignored, replaced wholesale, same bytes for the same
input). It runs before `dev`, `build`, `typecheck`, `lint` and the test scripts (package `pre*`
hooks, and the vitest global setup), and inside the CDK app before the UI source asset is created
(`infra/space_sync.py`), so a changed Space changes the asset hash. It fails on a manifest that
does not satisfy the schema, drops a customer Space whose id is in `first-party.yaml` with a
warning, leaves the copy alone when there is no `extensions/` folder (the UI build), and skips
`example: true` Spaces when `MEDIALAKE_SPACES_EXCLUDE_EXAMPLES=1` (CDK context
`spaces_exclude_examples`).

The directory name **is** the id, and the version directory name **is** the version
(G5). No `v` prefix.

## 2. `release.yaml` — the release record

Every version directory carries one. Same schema for all families
(`shared_utilities.release.ReleaseRecord`; JSON Schema at `docs/api/release.schema.json`).

```yaml
api_version: medialake.release/v1
released_at: 2026-09-06          # YYYY-MM-DD — a date, not a timestamp
date_source: authored            # authored | git-backfill (backfill is historical only)
change_kind: fix                 # feature | fix | dependency-bump | breaking
breaking: false                  # must equal (change_kind == breaking)
supersedes: 1.2.0                # optional; must be the previous version directory
source_commit_sha: 3777fccb0     # optional
pin_reason: …                    # templates only
notes: |
  What changed, for a reader. Markdown. Never empty.
```

**`change_kind` must agree with the version delta** (G9):

| Delta | Allowed kinds | Meaning |
|---|---|---|
| major (`1.x → 2.0.0`) | `breaking` | something changed incompatibly |
| minor (`1.2.x → 1.3.0`) | `feature` | added, existing behaviour preserved |
| patch (`1.2.0 → 1.2.1`) | `fix`, `dependency-bump` | behaviour preserved; `dependency-bump` = the body is byte-identical and only picks up newer dependencies |

This is what makes `~x.y.z` node ranges trustworthy: a patch really is a patch
because the record says so and the gate refuses otherwise.

**Immutable.** Once a version is published, its record is never edited. Fix a mistake
in a later version's notes. Release rows are written once (`attribute_not_exists`)
everywhere.

**Dates.** A release happened on a day; `released_at` is that day. It is widened to
`T00:00:00Z` at the API boundary. Historical versions carry `date_source:
git-backfill` (the day they appeared on `main`); every new version is `authored`.
G3 compares every date to the repository inception date recorded from root commit
`39cdec86d50ca3f26da620771ab4c665dc336619`, so the same floor applies in full clones,
shallow clones, and source archives.

**Parallel histories.** G2 normally requires dates to increase and `supersedes` to name the
adjacent semver directory. When independently valid branches add a patch and a minor or major
from the same predecessor, merging both can make those immutable records look nonlinear. G2
keeps a predicate-level ceiling for the known branch unions: each exemption identifies the
artifact, adjacent versions, and only the affected `released_at` or `supersedes` predicate, with
a reason. The gate fails if an exemption loses its reason, names missing or nonadjacent history,
or no longer describes a violation. Every other anomaly, including the other predicate on an
exempted pair, remains an error.

## 3. Manifests are strict

Every manifest model is a `SourceManifestModel` (`extra="forbid"`). An unknown key is
a parse error naming the key and the file. There is no "the parser ignored it".

Adding a field to a manifest therefore means: add it to the Pydantic model first,
run `make gen-schemas` (the JSON Schema docs are generated; G11 fails if stale),
then write it in the file.

## 4. README.md — the living document

One per artifact, at the artifact root. H1 equals the manifest's display name
(G7/G13); the first paragraph is the long-form "what it is"; optional H2s from
`When to use`, `Inputs`, `Outputs`, `Gotchas`, `Migration`. The manifest's
`description` is a **label** (≤ 200 characters) for cards and tooltips — not the
place for prose.

Three kinds of prose, three homes:

| Prose | Home | Scope | Lifecycle |
|---|---|---|---|
| one-line label | `description` | per version | frozen with the version |
| what it is, when to use it, gotchas | `README.md` | per artifact | living |
| what changed | `release.yaml` notes | per version | immutable |

For nodes, do **not** restate inputs/outputs/parameters in the README — the
manifest declares them and the user guide's node reference renders them
(`make gen-docs`).

## 5. Derivations — what used to be pinned

| Was | Now derived from | By |
|---|---|---|
| `pipeline-node-manifest.json` (build registry) | manifests carrying a `build` block | `layers/build_config/node_registry.py` |
| `image-manifest.json` at `extensions/images/` (image registry + build order) | every `image-manifest.json`, sorted over `build.base_image` | `layers/build_config/image_registry.py` |
| `HYDRATED_*` tuples in CDK constants | `spec.hydration.platform: true` (highest per artifact) | `infra/hydration.py` |
| hardcoded agent source path / image tag | highest version dir under `extensions/agents/<id>/` | `infra/hydration.py` |
| hand-written JSON Schema docs | the Pydantic models (and `image_registry.IMAGE_MANIFEST_SCHEMA`) | `make gen-schemas` |
| node reference docs | manifests + READMEs + release records | `make gen-docs` |

You never edit any of those outputs. You edit the manifest.

## 6. Node version ranges — patches flow, minors are released

> Freeze at publish what publish can enumerate; resolve at import what is per-deployment.

A shipped pipeline body node carries a `version` (the tested floor); its range is
`~version` by default (patches only) or an explicit `versionRange`. The concrete pin
is chosen **when the pipeline is created**, against that deployment's node catalog,
one version per node type. Then:

- a node **patch** is adopted automatically by every deployed pipeline in range and redeployed (per-pipeline opt-out `auto_adopt_patches`);
- a node **minor** moves a template only by a **release** — `scripts/bump-node-deps.py` cuts the `dependency-bump` versions and CI opens the MR;
- a node **major** is authored: the body probably changes.

A template that deliberately stays behind carries `pin_reason` in its newest
`release.yaml`, which G14 honours. A pipeline listed in `extensions/templates/unmaintained.yaml`
is skipped altogether: it gets no new release, so no bump is cut for it and G14 does not
report it.

## 7. Gates — `make lint`

All static, no AWS. Run `make lint-extensions` (warn) or `make lint-extensions STRICT=1`.

| Gate | Checks | Typical message | Fix |
|---|---|---|---|
| G1 | every version dir has a valid `release.yaml`; manifest parses under `extra="forbid"` | `unknown key 'foo'` / `missing release.yaml` | remove the key or add it to the model; write the record |
| G2 | `released_at` non-decreasing with semver; `supersedes` names the previous dir; only reasoned, live predicate exemptions admit known branch unions | `released_at 2026-05-01 predates 1.2.0 (2026-06-01)` | fix new history; a stale, missing, or nonviolating exemption is itself an error |
| G3 | no future dates; none before the root-commit inception constant; `git-backfill` only on historical versions | `git-backfill on a release dated 2026-10-01` | new releases are `authored` |
| G4 | node `parameters` declared once; generated `config_schema` mirrors them | `legacy configuration key(s) ['fields']` | declare `parameters` only |
| G5 | dir == id; version dir == version; no `v` prefix | `directory is 'x' but the manifest declares 'y'` | rename one |
| G6 | build set, hydrated set, agent versions derive cleanly | `build.source_path 'src' does not exist` | fix the block |
| G7 | `description` ≤ 200; README at root with the right H1; none in version dirs | `description is 638 chars (cap 200)` | move prose to README |
| G8 | anti-regression: a parsed record carries `released_at` | — | never fires unless the base model changed |
| G9 | `change_kind` ⇔ version delta; `breaking` ⇔ kind; `supersedes` present; a first version is `breaking` only past major 1 (its earlier majors were removed) | `change_kind 'feature' does not fit 1.2.0 → 1.2.1` | it is a `fix`, or bump the minor |
| G10 | one node range per type per shipped pipeline; every range satisfiable in-repo | `range '~2.0.0' is satisfied by no shipped node version` | pin a version that exists |
| G11 | committed generated docs equal the generator output | `stale; run make gen-docs` | run it |
| G12 | user-guide examples parse; every link/route/id named exists | `app:/workflows/templates/x: no shipped template 'x'` | fix the doc |
| G13 | every node has a reference page | `no reference page; run make gen-docs` | run it |
| G14 | no template behind a node minor without a bump or `pin_reason` | `s3-copy ~1.2.0 is behind 1.3.0 [feature]` | `scripts/bump-node-deps.py --write`, or add `pin_reason` |
| G19 | retired node versions are declared consistently (`extensions/nodes/retired.yaml`) and no shipped template uses one | — | move the template off the retired version |
| G20 | every external `FROM` is in `layers/build_config/base-images.lock.json` with a valid digest; no unused entry | `line 6: FROM public.ecr.aws/x:1 is not in base-images.lock.json` | `python3 scripts/bump-base-images.py` (never edit the lock by hand) |
| G21 | every model package validates against `ModelPackage` and the trusted driver registry (`extensions/model-runtime-drivers/registry.yaml`); each `images[].ref` exists and builds for its architecture | `DRIVER_NOT_ACCEPTED at spec.runtime.drivers.0.driver` | reference a `planned`+ driver, fix the range, config or image source |
| G24 | a node's one-line texts (`summary`, `help`, `not_applicable_reason`, derived reasons, `decides_failure` sentences) are one line of at most 90 characters with no markdown but `inline code`, and `summary` is not the title; a version with `locales/` has `fr.json` translating exactly the text it holds, under the same caps, and the node has a `README.fr.md` with the headings of `README.md`; every block version has its `fr.json` (name, description, member labels and preset text by id) and every block its `README.fr.md` | `fr: parameters.model.help is not translated` | translate the path, or remove the stale key |
| G25 | `sections` unique, used and not titled "Required" or "Other options"; `section` declared and not on a required parameter; conditions name a sibling (in the same group for a child) and a legal value; `visible_when` or `applies_when`, not both; `derived` has options covering its values, no default, no chain; `model_capability` binds a sibling `model_reference` with a key that fits the type; `decides_failure` sentences differ | `parameters.mode.applies_when: 'nope' is not a sibling parameter` | name the parameter that exists |
| G26 | `fires_when` only on data output ports and naming parameters; every derived value leaves a data port firing; each newest version's data output ports declare `output_schema`, except the frozen backlog `scripts/extlint/g26_pending_port_schemas.json` (shrink-only) | `output port 'result' declares no output_schema` | declare the fields, and drop the backlog entry |
| G27 | `compute` declared exactly when the `execution_pattern` runs node code, of the matching type, parsing under that type's keys and bounds; a Lambda runs at most 900 s | `compute.type: 'fargate' does not run execution_pattern 'lambda'; use 'lambda'` | declare the pattern's type |
| G29 | every Space `scopes` entry parses under the permission grammar (resource catalogued or `spaces.<id>`, action catalogued); `first-party.yaml` is a sorted list of unique, well-formed ids | `scope 'assets:nope' does not parse: Invalid action` | use a catalogued permission; sort the list |

## 8. Automation

- `make gen-schemas` — JSON Schema docs from the models.
- `make gen-docs` — the node reference.
- `scripts/bump-node-deps.py --check | --write` — templates behind a node minor; the CI job `bump-node-deps` runs `--write` on merge to `main` when `extensions/nodes/**` changed and opens an MR.
- `scripts/lint-extensions.py` — all gates; `--gates G1,G9` to pick; `--verbose` for every finding.

## 9. Cutting a version — the short form

1. Copy the previous version directory to the new semver dir.
2. Edit the manifest and content. Bump `version` (nodes) / `declared_version` and `repo_path` (templates) to match the directory.
3. Write `release.yaml`: today's date, the right `change_kind`, `supersedes`, real notes.
4. Update the artifact `README.md` if what-it-is changed.
5. `make lint-extensions STRICT=1`, `make gen-docs`, `make test-scope`.

The per-family pages walk through this with a real example.
