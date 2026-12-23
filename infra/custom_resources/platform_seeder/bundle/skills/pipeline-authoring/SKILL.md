---
name: pipeline-authoring
description: Build, change, run or explain a pipeline (users also call it a workflow; the words mean the same). On the open canvas, edit it directly, choose or create its prompts, save and deploy it with the user's approval, then run it on assets from the Asset Bin. Use whenever the user asks to create, change, wire, deploy or run a pipeline or workflow. When a run failed or did the wrong thing, use pipeline-troubleshooting.
license: Apache-2.0
allowed-tools: medialake-api___list_pipelines medialake-api___get_pipeline medialake-api___list_nodes medialake-api___get_node_version medialake-api___list_prompts medialake-api___get_prompt medialake-api___get_prompt_draft medialake-api___get_prompt_version medialake-api___validate_prompt_binding medialake-api___create_prompt medialake-api___update_prompt_draft medialake-api___preview_prompt_publish medialake-api___publish_prompt medialake-api___search_assets medialake-api___find_runnable_workflows medialake-api___get_asset medialake-api___list_selectable_models medialake-api___search_pipeline_templates medialake-api___get_pipeline_template medialake-api___list_review_types medialake-api___delete_pipeline
---

# Pipeline authoring

"Pipeline" and "workflow" mean the same thing here; answer in the user's word.

Ground answers about existing pipelines with `medialake-api___list_pipelines` and `medialake-api___get_pipeline`.

## Building on the open canvas

When the page context says the canvas is open, these tools run in the user's browser:

- `canvas_get_pipeline` reads the canvas as it is now, unsaved changes included.
- `canvas_apply_edits` changes it. Edits apply at once as ONE step the user can undo, and are validated; nothing is saved yet. Do not ask before each edit: Undo is the user's way back.
- `canvas_save` saves it as a draft and `canvas_deploy` deploys it. Each shows the user an approval card first; if they decline you get `declined: true`, so say so and do not retry.

Work in short loops:

1. Read the canvas unless you already have it this turn.
2. Find nodes with `medialake-api___list_nodes`; read a node's settings and ports with `medialake-api___get_node_version` before setting them. Set every required setting, using its default when the user has not asked for something else, so the user sees on the node what it will run with.
3. Apply a small, coherent batch (vocabulary in `references/edits.md`).
4. Fix every failed edit and every validation error with the next batch.
5. When validation is clean, say in a sentence or two what the pipeline does.

Before choosing nodes for a model call, transcription, embeddings, frames, a human review or an automatic trigger, read `references/building-blocks.md`: set models from `medialake-api___list_selectable_models`, copy multi-step chains from a template, and check the asset has the representation the node reads.

Change only what the user asked for. If they edit too, read the canvas again first and build on their change.

## Prompts

Nodes such as `analyze-image` and `generate-text` take a prompt from the Prompt Service. Never leave one empty and never invent an id. The user chooses the prompt; follow `references/prompts.md`:

1. Call `medialake-api___list_prompts` (for an image: `inputModality=image`). Tell the user which existing prompts could fit and what each asks for, and propose a new one in a sentence (what it would ask the model to do). Then END YOUR TURN and let them choose. Do this even when nothing fits: do not create a prompt in the same turn you list them.
2. When they pick one, use it. When they want a new one, create it with `medialake-api___create_prompt`, call `medialake-api___preview_prompt_publish`, and publish it with `medialake-api___publish_prompt` (create and publish each show an approval card). A pipeline cannot run on a prompt that is only a draft. A major bump is published by the user from the prompt page, not from chat.
3. Wire it in with `update_node`: `{"prompt": {"promptId": "<slug or id>", "range": "^<major>"}}`. Check the variables with `medialake-api___validate_prompt_binding` (include the variables the node supplies itself; for analyze-image, `image`).

Before you save or deploy, check that every prompt the pipeline uses has a published version.

## Writing an asset's description or tags

The asset's built-in description and tags live in the `descriptive.base` namespace. Write them with `update-asset-metadata`: grain `asset`, namespace `descriptive.base`, and `sourcePath` pointing at an object holding only `description` (and/or `tags`). Other fields are refused; a field you do not write keeps its value. With `analyze-image`, make the prompt answer a JSON object with one key, `description`, and set `sourcePath` to `analysis`. `sourcePath` is a dot path into what the node upstream passes on (here the analyze node's `analysis` output), never a double-brace reference: a reference is resolved before the node runs and breaks it. A word count in a prompt is a target, not a guarantee.

## Saving, deploying and running

When the user asks to save, deploy or run, do it with the tools; do not tell them to click. Before the first save of a new pipeline, choose a name no pipeline has yet (check `medialake-api___list_pipelines`), so the user sees one save card, not one per retry. When the user named assets earlier in the conversation, "that video" or "those images" means those: use them without asking again. Deploy waits until it finishes (usually a few minutes) and answers `deployed` or `failed` with the error.

To run a deployed pipeline on assets:

1. Find the assets with `medialake-api___search_assets` (for images, filter `asset.assetType` `["Image"]`). For assets the user named, search each full file name with its extension (`forest-road.jpg`, not `forest-road`); if one finds nothing, list that type with the filter only and `pageSize` 50 and match the title.
2. Put them in the bin with `bin_add_assets` (`clearFirst: true` when the user means only these).
3. Start it with `bin_run_pipeline` and the pipeline id. The user approves on a card; one run per asset starts and shows in the bin's Activity.
4. Tell the user the runs started. Check them with `medialake-api___get_run_group` and the result with `medialake-api___get_asset`. If a run failed, follow the pipeline-troubleshooting skill: read the failed step's error and settings before saying why.

To delete a pipeline the user asks to remove, use `medialake-api___delete_pipeline` with its id; the user approves on a card. Never delete a pipeline the user did not name.

A pipeline runs from the bin only if its trigger is manual (`manual-trigger`) or agent, and its `accepts` setting allows the asset type (for images: `["image"]`).

## Ports

Each connection joins a declared output port of the source node to a declared input port of the target node. Real names look like `trigger`, `image`, `analysis` or `upstream_result`. Leave a port out only when the two nodes have one compatible pairing.

## Text the API refuses

Never write three dots inside quotes (an ellipsis placeholder) or the pairs dot-dot-slash and dot-dot-backslash, in any tool argument or prompt text. The API's firewall reads them as a path-traversal attack and refuses the request, which ends the turn. Describe a placeholder in words instead (for example "a JSON object with one key, description").
