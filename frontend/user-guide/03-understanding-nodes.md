# Understanding nodes

**You want to:** know what you are placing on the canvas, read a node's reference
page, and understand what a version means for a pipeline you have deployed.

## What a node is

A node is one reusable step. It has:

- **A type** — its id, like `s3-copy` or `transcribe-audio`. The palette groups types by category (triggers, media processing, content analysis, asset operations, flow…).
- **Versions** — `1.2.0`, `1.2.1`, `1.3.0`. Each version is frozen once released: same behaviour forever, with its own release date and notes.
- **Inputs and outputs** — the handles on the left and right of the node on the canvas. Each has a name and the kinds of data it accepts or produces; edges connect an output handle to an input handle.
- **Parameters** — the settings you fill in. Each parameter has a type (text, number, select, boolean, a reference to a prompt or model…), an optional default, and a **mode**:
  - *config* — you set it in the settings panel;
  - *wired* — it arrives from an upstream node through a reference, and has no form control;
  - *either* — it has a control, and can also be wired.
- **A face** — the compact view on the canvas. Some parameters are marked to show on the face as editable chips, so the common settings are one click away.
- **An execution pattern** — how it runs: most run as a function; some hand off to a queue, a container, or wait for an external system. You never configure this; it is part of the node.
- **A release history** — when each version came out and what changed.

You do not author nodes. A developer adds one to the platform and it appears in the
palette on the next deployment. (Authoring nodes from inside the app is planned; for
now, the developer documentation covers it.)

## Reading a node's reference page

Every node has a page in the [Node reference](10-node-reference/index.md), generated
from the same definition the catalog uses. Read it top to bottom:

1. The one-line description and the current version.
2. The long-form description: what it is for, when to use it, gotchas.
3. **Inputs** and **Outputs** — the handle names you will see on the canvas, and what flows through them. When you write a reference like `{{nodes.s3_copy.output.copied}}`, `copied` is an output handle name from this table.
4. **Parameters** — every setting, with its mode and default.
5. **Versions** — newest first, with dates and a one-line summary of each change.

You can reach the same information from **Workflows → Nodes**: each row has a
*Version history* action.

## Versions on the canvas

When you drop a node onto the canvas it takes the newest version. The version badge
on the node tells you which. If a newer version exists for a node you already have,
an update badge appears; clicking it moves the node to the newer version — on the
canvas only. Nothing changes in the running pipeline until you deploy.

What a version bump means, and what it does to a deployed pipeline:

| Bump | Example | Meaning | Deployed pipelines |
|---|---|---|---|
| **patch** | `1.2.0 → 1.2.1` | a fix; behaviour preserved | adopted automatically and redeployed (chapter 8) |
| **minor** | `1.2.0 → 1.3.0` | something added; existing behaviour preserved | shown as an available update; you decide |
| **major** | `1.2.0 → 2.0.0` | something changed incompatibly | shown as an available update; expect to edit the pipeline |

This is why the Templates catalog labels releases *Fix*, *Feature*, *Breaking*: the
label and the version number say the same thing, and the platform checks that they do.

## Choosing a version deliberately

A step stays on its version until you move it. To move, open the step's settings,
go to **Docs › Change Log** and choose **Update to** on a newer version, or press the
update badge on the node card. Either way the update applies to **every step of that
node** in the pipeline: one confirm says how many steps, whether the update is
breaking, which settings the new version no longer has, and which links it removes.
From the Change Log the update applies when you save the panel; from the badge it
applies at once. One **Undo** reverts it. Stay on a version when a newer one changes
an output you depend on and you are not ready to follow. A pipeline still takes
patches of its version (they are fixes), but will not move to a different minor or
major on its own.

## When it goes wrong

- **A node in the palette is greyed or marked deprecated.** It still works in existing pipelines but should not be used for new ones; its deprecation message names the replacement.
- **A node version is marked retired.** Unlike a deprecated version it no longer works, even in existing pipelines: it calls something the platform has removed. Save and deploy refuse it with `PIPE_036`, naming the version to use. A pipeline whose range already allows that version moves to it by itself.
- **An edge will not connect.** The output's data kinds do not include what the input accepts. Check both handles in the reference page; often a converter node (or a different output handle) is what you want.
- **A parameter you expect is not in the settings panel.** It is probably *wired*: set upstream, not by hand. The reference page's Parameters table says so.
- **Two nodes of the same type show different versions on one canvas.** The platform refuses to deploy that (`PIPE_MIXED_NODE_VERSIONS`) — chapter 8. Use the update badge to bring them to the same version.

Next: [Building on the canvas](04-canvas.md).
