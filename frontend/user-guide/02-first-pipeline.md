# Your first pipeline, from a template

**You want to:** get a working pipeline into your account, run it on something, and
see the result — without building anything yet.

We will import the **Pipeline Basics — Learning Pack**: five tiny pipelines made for
this guide. They cost almost nothing to run (no transcoding, no models) and each one
demonstrates one idea the later chapters explain.

## 1. Find it in the catalog

Go to **Workflows → Templates**. The catalog lists packages and single pipelines,
with a category, tags, and when each entry was last released. Search for
*learning*, or open it directly: [Pipeline Basics — Learning Pack](app:/workflows/templates/pipeline-basics-learning-pack).

## 2. Read the release

The entry page shows the newest release selected. Before importing anything, look at
three things:

- **The version picker.** Every release has a date and a label: *Feature*, *Fix*, *Dependency update* or *Breaking*. A *Dependency update* changes nothing of its own — it picks up newer versions of the things it depends on — so if two versions look identical, that label is why.
- **What changed.** The release notes. For a first version they say so.
- **What this creates.** A package lists the pipelines (and prompts, schemas) it will create in your account, with the version range each one is resolved from.

The learning pack creates five pipelines. Every one is `~1.0.0` — read that as "1.0.0
and its bug fixes".

## 3. Import

Press **Import 1.0.0**. The import page has three parts:

**Variables.** Templates leave some values to you. A variable with a default is
optional; one without a default is *required*, and the import cannot proceed until
you fill it. The learning pack has two required variables — `source_pipeline_id` and
`child_pipeline_id` — because they are the ids of *other* pipelines in *your*
account, which no template can know in advance.

For now, leave them empty. The import will create the three pipelines that need
nothing and **park** the two that do, waiting for you. That is the intended
behaviour, and chapter 7 comes back to finish them.

Notice `wait_seconds` on *Learn: First Pipeline*: it has a default (2). Change it if
you like. This is the `${…}` syntax from chapter 5 — filled once, here, at import.

**Plan.** As you type, the preview updates: which resources will be created, which
are waiting on a value, and whether anything needs an integration (the learning
pack needs none).

**Submit.** Starts an import job and takes you to its page. Each resource shows
`pending → created` (or `parked`). A job for the learning pack finishes in seconds.

## 4. Open it on the canvas

From the job page, or from **Workflows → Pipelines**, open **Learn: First Pipeline**.
You are on the canvas. Left to right:

1. `Run on an asset` — a `manual-trigger`.
2. `Wait 2s` — a `delay`.
3. `Echo the trigger payload` — an `echo-rs`.
4. `Copy the original into Derived` — an `s3-copy`.
5. `Register as proxy/web` — a `representation-register`.

Click a node to open its settings. Click the `s3-copy` node and look at **Asset ID**:
it reads `{{nodes.manual_trigger.output.asset_id}}`. That is a *runtime reference*
— it will be filled on every run, from whatever asset you ran on. Chapter 5.

The pipeline is `draft`. Press **Deploy** (top right), confirm, and watch the
progress panel step through the stages from chapter 1. A minute later it is
`deployed`.

## 5. Run it on an image

Go to **Assets**, find an image, and add it to the **asset bin** (bottom of the
screen). Open the bin, select the image, and choose **Learn: First Pipeline** from
the pipeline picker — it lists pipelines whose trigger accepts your selection. Launch.

Then go to **Workflows → Executions**. Your run appears at the top, moving through
the five steps. When it finishes:

- Click the `echo` step and open its output: that is the trigger payload the pipeline saw — including the `asset_id` the reference above resolved to.
- Open the asset: it now has a new `proxy/web` representation, which is the copy the last two nodes made.

That is a complete pipeline: triggered on an asset, transformed it, produced a
representation. Everything else in this guide is a variation on it.

## When it goes wrong

- **The catalog does not list the learning pack.** The deployment predates it, or the catalog is still seeding. The platform team can confirm; the pack ships with the product.
- **Import says a resource is not eligible.** The eligibility banner names why (a capability or region this deployment lacks). The learning pack requires none, so this points at a deployment problem, not at you.
- **Deploy fails.** Read the progress panel — it names the stage and the error. Chapter 8 lists the errors you can cause yourself; anything else, report with the pipeline id.
- **The pipeline is not in the asset bin's picker.** The picker only lists pipelines whose trigger accepts the selected assets and which are `deployed`. Check the status badge.
- **The run failed at `s3-copy`.** You probably ran it on something that is not an image, or the asset has no source representation yet. Try a freshly ingested JPEG.

Next: [Understanding nodes](03-understanding-nodes.md).
