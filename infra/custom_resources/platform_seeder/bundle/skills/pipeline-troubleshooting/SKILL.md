---
name: pipeline-troubleshooting
description: Find out why a pipeline (workflow) run failed or did the wrong thing, from its steps, the settings each node actually ran with, its input, output and error, and its logs; then fix the pipeline, redeploy it with the user's approval and run it again to check the fix. Use when a run failed, is stuck, or finished without the expected result, or when the user asks why a pipeline or run did not work.
license: Apache-2.0
allowed-tools: medialake-api___get_run_group medialake-api___list_pipeline_executions medialake-api___get_pipeline_execution medialake-api___list_execution_steps medialake-api___get_step_documents medialake-api___get_step_logs medialake-api___search_execution_logs medialake-api___get_execution_snapshot medialake-api___get_pipeline medialake-api___get_node_version medialake-api___get_prompt medialake-api___validate_prompt_binding medialake-api___get_asset medialake-api___list_selectable_models medialake-api___search_pipeline_templates medialake-api___get_pipeline_template
---

# Pipeline troubleshooting

"Pipeline" and "workflow" mean the same thing; use the user's word. Find the cause from the run's own records before you say anything about it. Never offer a guess (a model not being enabled, a permission) as the cause when you can read the error instead.

## 1. Find the run

- You started it with `bin_run_pipeline`: you have the run group id. Call `medialake-api___get_run_group`; each subject has an `executionId` and a status.
- Otherwise call `medialake-api___list_pipeline_executions` with `pipeline_id` (and `status` `failed` when the user means a failure). Executions come newest first.
- Several runs failed the same way: read one fully, then check the others' steps only to confirm they match.

## 2. Find the step that failed

Call `medialake-api___list_execution_steps` with the execution id. The failed node step has `status` `failed`, a `stepName` (the node's alias), `errorType`, `errorClass` and `errorMessage`. Steps named `Handle_<id>_Error` are the pipeline's own failure handling, not the cause; skip them. No step failed but the execution did: read `medialake-api___get_pipeline_execution` for the execution-level error.

## 3. Read the evidence

For the failed step, in this order, stopping once the cause is clear:

1. `medialake-api___get_step_documents` (`pipeline_id`, `execution_id`, `step_id` = the `stepName`). Read the `error` document (class, message, context), then `config`: the settings the node actually ran with, after references were filled in. Read `input` when the error is about what the node received, and an upstream step's `output` when a path or reference into it is wrong.
2. `medialake-api___get_node_version` for the node type and the version that ran (`nodeVersion`): its parameters, which are required, their defaults and allowed values, and its ports. Compare them with `config`.
3. `medialake-api___get_step_logs` for the same step, with `q` set to a word from the error or `ERROR`, when the error document is short or generic.
4. `medialake-api___search_execution_logs` when you do not know which step logged something, for example an asset id or an error string.
5. `medialake-api___get_execution_snapshot` shows the pipeline as it ran. Compare it with `medialake-api___get_pipeline` to see whether a fix has been saved or deployed since.

`references/failures.md` maps the common errors to their causes and fixes.

## 4. Tell the user what you found

Say which step failed, quote the error message, and name the cause with the evidence: the setting, the input value or the log line. Keep it short. Say what you checked and what you did not.

## 5. Fix it, when the fix is in the pipeline

Settings, wiring, paths and prompts are yours to fix. Follow the pipeline-authoring skill:

1. The canvas must be open on this pipeline. When it is not, offer to open it (a navigate action to `/workflows/canvas/<pipeline id>`), then end your turn.
2. Read it with `canvas_get_pipeline`, change it with `canvas_apply_edits`, and fix any validation error.
3. Save with `canvas_save` and deploy with `canvas_deploy`; the user approves each on a card. A run only uses the deployed pipeline.
4. Run it again on the same assets: `bin_add_assets` with the failed runs' asset ids (`clearFirst: true`), then `bin_run_pipeline`. The user approves on a card.

A fix to a prompt (wording, its JSON answer, a missing published version) is made with the prompt tools; a pipeline bound to a major range (`^1`) or a label picks up a newly published patch or minor version without a redeploy.

Do not change things the evidence does not point to. If the evidence shows the cause is outside the pipeline (storage or model access, a service error, a quota), do not edit the pipeline: say what failed, quote it, and say who can fix it (usually a Media Lake administrator).

## 6. Check the fix

Do not end your turn right after the new run starts. Call `medialake-api___get_run_group` with the new run group id; while subjects are still running, call it again (a run usually takes under a minute; stop after about six checks and say it is still running). When they finish, check the result itself, for example the description with `medialake-api___get_asset`.

If any run failed again, go back to step 2 with that execution: a first fix often uncovers the next problem. Tell the user what the new failure is and fix it the same way. When every run succeeded, say so and quote a line of the result.
