# Orientation

**You want to:** understand what a pipeline is, find the screens you will use, and
read the status badges without guessing.

## What a pipeline is

A pipeline is a graph. On the left is a **trigger** — the event that starts a run.
To its right are **nodes** — steps that each do one thing (copy a file, transcribe
audio, call a model, register a new version of an asset). **Edges** connect an output
of one node to an input of the next, and carry the data along.

Every run of a pipeline is an **execution**. It starts when the trigger fires, moves
through the nodes in order (or in parallel where the graph allows), and ends
succeeded or failed. You can watch it live and replay it afterwards.

A pipeline is not running code you wrote. Every node is a versioned, tested unit
from the **node catalog**; you choose which nodes, in what order, with what
settings. That is the whole job.

## Where things are

Everything in this guide lives under **Workflows** in the left rail:

| Page | What it is for |
|---|---|
| **Pipelines** | The list of your pipelines, their status, and the actions on them (deploy, pause, open). |
| **Canvas** | Where you build and edit a pipeline. |
| **Templates** | The catalog of ready-made pipelines and packages you can import. This is where the learning pack lives. |
| **Executions** | Every run, with its steps, timings, outputs and errors. |
| **Nodes** | The node catalog: what each node does, its versions, and its history. |
| **Prompts**, **Agents**, **Integrations**, **AI models**, **Presets**, **Skills** | Supporting resources some nodes use. You will meet Prompts in chapter 5; the rest can wait. |

Two other places matter:

- The **asset bin** (bottom of the screen, on asset pages) is how you run a pipeline on assets you have picked. Chapter 2 uses it.
- The **chat panel** (right edge) is the AI assistant. On the canvas it can propose changes to your pipeline; chapter 4 covers it.

## The lifecycle of a pipeline

A pipeline has a status, shown as a badge on the Pipelines list and the canvas. The
ones you will see most:

| Status | Meaning | What you can do |
|---|---|---|
| `draft` | Saved, never deployed. Runs nothing. | Edit freely; deploy when ready. |
| `initializing` → `validating` → `provisioning` → `creating resources` → `processing nodes` → `building` → `creating state machine` → `creating event rules` → `finalizing` | The stages of a deploy, in order. Usually a minute or two. | Wait. The progress panel on the canvas shows which stage you are in. |
| `deployed` | Live. Its trigger is armed and will start executions. | Run it; edit and redeploy; pause. |
| `paused` | Deployed, but the trigger is disarmed. | Resume, or edit and redeploy. |
| `failed` | The last deploy did not complete. Whatever was live before is still live. | Read the error in the progress panel, fix, redeploy. |

Two facts that save confusion later:

- **Editing a deployed pipeline does not change what is running.** The canvas shows a *redeploy needed* banner until you deploy again. Chapter 8.
- **A pipeline's node versions are pinned when you deploy it**, and stay pinned — except that bug-fix (patch) releases of a node are adopted automatically. Chapter 8 explains what moves on its own and how to turn that off per pipeline.

## Vocabulary you will see everywhere

- **Asset** — a media item (video, image, audio, document) and everything known about it.
- **Representation** — one concrete file (or file set) of an asset with a purpose: the original, a viewing proxy, a thumbnail, a transcript. Pipelines mostly *produce* representations.
- **Template** — a ready-made pipeline (or package of pipelines and their prompts/schemas) you import from the Templates catalog. Importing creates *your* copy; the template does not change afterwards.
- **Version** — nodes, templates and pipelines are all versioned, always `major.minor.patch`. A patch is a fix; a minor adds something; a major may break something. Chapter 3 and chapter 8 lean on this.

## When it goes wrong

- **You cannot see Workflows in the rail.** You do not have pipeline permissions. Ask your tenant administrator.
- **The Pipelines list is empty on a fresh deployment.** Some default pipelines arrive automatically ("hydrated"); if none did, the deployment is still seeding — wait a minute and refresh. If it stays empty, the platform team needs to look at the deployment.
- **A badge shows a status not in the table above.** `deleting` / `deleted` are what they say. Anything else, screenshot it and report it — the table is meant to be complete.

Next: [Your first pipeline, from a template](02-first-pipeline.md).
