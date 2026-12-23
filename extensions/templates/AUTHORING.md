# Authoring a template version

Read [`extensions/README.md`](../README.md) first. This page is what is specific to
standalone resources and packages.

## Files

```
extensions/templates/resources/<kind>s/<id>/     # kinds: pipelines, prompts, schemas, skills, entity-views
  README.md
  <version>/
    manifest.yaml            # kind: StandaloneResource — backend/src/templates/domain/manifests.py
    release.yaml
    body.json | body.md      # the content (spec.body.path)
    prompt.json              # optional, pipelines: a prompt seeded alongside

extensions/templates/packages/<id>/
  README.md
  <version>/
    manifest.yaml            # kind: TemplatePackage — references resources, never embeds bodies
    release.yaml
```

## `manifest.yaml` — the parts that matter here

```yaml
metadata:
  standalone_resource_id: learn-first-pipeline     # == directory (G5)
  name: "Learn: First Pipeline"                    # README H1 must equal this (G7)
  kind: pipeline
  description: >-                                  # ≤ 200 chars — a label
    …
spec:
  declared_version: 1.0.0                          # == version directory (G5)
  hydration:
    auto: true        # fit to hydrate unattended (no bindings, no default-less variables)
    platform: false   # SELECTED: every deployment hydrates the highest platform: true version
  source:
    repo_path: extensions/templates/resources/pipelines/learn-first-pipeline/1.0.0   # this dir
  body: {content_type: application/json, path: body.json}
  variables:
    - name: wait_seconds
      type: number
      required: false
      default: 2
      description: >-
        …
    - name: first_pipeline_name
      substitute_into: display_name              # targets the resource's name, not its body
      …
  node_requirements: []                           # integration bindings per node, when any
  dependencies: []
```

**Hydration is two flags.** `auto` says the version *can* be hydrated with nobody
present. `platform` says every deployment *does* hydrate this artifact — at its
highest `platform: true` version. There is no CDK list; `infra/hydration.py` derives
it, and `platform` without `auto` is refused.

**Variables** are package-scoped: two resources in one package must not declare the
same display-name variable (the publish gate refuses it). A variable without a
default is required and parks the import until supplied.

## Pipeline bodies and node versions

A body node carries `nodeType` and `version`. The `version` is the **tested floor**;
its range is `~version` (patches) unless you set `versionRange`. Rules the gates hold:

- every instance of one node type in the newest version of a template declares the same range (G10; `PIPE_MIXED_NODE_VERSIONS` by construction);
- some shipped node version satisfies the range (G10) — a template must not be importable but undeployable.

When a node ships a **minor**, do not edit your body by hand: `scripts/bump-node-deps.py --write`
cuts the `dependency-bump` release (new version dir, `~<new>` pins, composed notes),
and CI does the same on merge. If your template must stay behind — an edge references
an input the new minor removed — add `pin_reason` to your newest `release.yaml` and
G14 leaves you alone until you remove it.

A node **major** is authored: re-read the node's reference page, edit the body, cut a
release with real notes.

## Naming models from a body

A node's `model` field points at the Models Service, and the id you write must be one
the target tenant will actually have. Two forms, two rules:

- **Provider model** — `{"kind": "providerModel", "providerId": "bedrock",
  "providerModelId": "anthropic.claude-3-5-sonnet-…"}`. The `providerId` **is the
  provider type** (`bedrock`, `twelvelabs`, `fireworks`, …). Onboarding sets it from
  the type and refuses anything else, so a body that names a type resolves on every
  tenant that has onboarded that provider. This is what the shipped library uses.
- **Alias** — `{"kind": "alias", "aliasId": "fast-chat"}`. An alias is tenant-owned,
  so the engine cannot create it for you; the body has to name a handle the tenant
  will have. That handle is **the slug of the alias's display name**: lowercase,
  runs of anything non-alphanumeric collapsed to one hyphen, no edge hyphens, ≤ 64
  chars — `"Fast Chat (EU)"` → `fast-chat-eu`. The create dialog shows the id it will
  mint as the name is typed, and the alias detail page shows it afterwards, so tell
  the installer "create an alias called *Fast Chat*" and the body already lines up.
  A second alias slugging to the same handle gets `-2`, `-3`, …; the first keeps the
  bare slug. `POST /models/aliases` still accepts an explicit `aliasId`, so a setup
  script can pin a handle exactly rather than rely on the name.

Neither id is renamed when the display name changes: the handle a body names is
stable for the life of the record.

## Self-hosted models

A pipeline whose nodes call a self-hosted model (`extensions/models/<model_id>`) declares
it, so an import installs it when it is missing:

```yaml
spec:
  model_requirements:
    - model_id: dinov2-vits14-reg-cls
      version_range: '>=1.0.0 <2.0.0'
```

- Declare it on the pipeline itself. A pipeline imported alone, or pulled in as another
  resource's dependency, has no package to say it for it. A package lists the models of
  its pipelines as well.
- The list must equal what the nodes call. `backend/tests/templates/test_package_model_requirements.py`
  derives it from the nodes the newest version pins, for every pipeline and every package.
- Content with `hydration.auto: true` may not declare a model: a model install takes longer
  than the deploy waits. Publish refuses it (`TEMPLATE-004`).
- Two resources in one import may ask for one model at different ranges. The import needs
  one version that satisfies both, or it is refused (`TEMPLATE-036`).

## `release.yaml`

Contract page. For templates, `change_kind: dependency-bump` is common and
legitimate: the body is byte-identical and only picks up newer resource versions
(resources ranges freeze at publish) or newer node minors (via the bump tool).

## Walkthrough: `learn-first-pipeline 1.0.0 → 1.0.1`

1. `cp -r extensions/templates/resources/pipelines/learn-first-pipeline/1.0.0 …/1.0.1`
2. In `1.0.1/manifest.yaml`: `declared_version: 1.0.1`, `repo_path: …/learn-first-pipeline/1.0.1`. Edit `body.json`.
3. `1.0.1/release.yaml` with `change_kind: fix`, `supersedes: 1.0.0`, real notes.
4. `make lint-extensions STRICT=1` — G1/G2/G5/G9/G10 as usual, plus the templates domain tests that read shipped content: `scripts/ci/backend-domain-tests.sh templates`.

A package that references the resource with `~1.0.0` picks 1.0.1 up on its next
publish without a change of its own.

## Retiring a template without deleting it

When a package is no longer used or maintained, list it in
`extensions/templates/unmaintained.yaml` (with `since`, `reason` and `use_instead`), and list
under `resources` every resource that only unmaintained packages carry, in any version. The
catalog seeder then skips every version of each entry at synth, so new deployments never
offer them, and hydration refuses to select one. Nothing is deleted: the directories, their
releases and their tests stay, a deployment that published an entry before keeps it, and an
installation keeps working.

Open each entry's README with a notice that starts `No longer used or maintained` and says
what to import instead. `backend/tests/templates/test_unmaintained_templates.py` fails when the
`resources` list differs from the computed set, when any other template depends on or names an
entry, when an entry declares hydration, or when a README loses its notice. Withdrawing a
template from the repository entirely is a separate, deliberate change.

The package gates leave listed packages out: the co-install check
(`backend/tests/templates/test_shipped_packages_install_together.py`) and the resource-floor
check (`backend/tests/templates/test_shipped_packages_track_their_resources.py`). So a resource
an unmaintained package shares with maintained ones can take a new version, or a new major,
without a release of the unmaintained package. A deployment that still has one installed has to
uninstall it before it can upgrade another package past the range the unmaintained one accepts.
Node minors leave listed pipelines alone too: `scripts/bump-node-deps.py` cuts no
`dependency-bump` release for one, and G14, which runs it, does not report one.
