# Prompts for pipeline nodes

A node that calls a model (`analyze-image`, `generate-text`, and others with a `prompt` setting) reads its instructions from a prompt in the Prompt Service. A prompt is one body with typed variables; a published version is `MAJOR.MINOR.PATCH`, and a node binds to a major range (`^1`), a label or an exact version.

## Choosing one

Call `list_prompts` (for an image: `inputModality=image`, `status=active`). For each candidate, tell the user its name and what it asks the model for (read `get_prompt_version` with its `latestVersion` when the summary is not enough). A prompt with no `latestVersion` cannot be used yet. Ask the user to choose one, or to create a new one.

## Creating one

Show the user the full text first. Then `create_prompt`, then `publish_prompt` with the prompt's `promptId` (both pause for the user's approval). An image description prompt for `analyze-image`:

```json
{
  "name": "Image description (150 words)",
  "slug": "image-description-150",
  "description": "A ~150-word description of an image, as JSON {description}.",
  "draft": {
    "body": "{{role \"system\"}}You describe images accurately. Describe only what you can see.\n{{role \"user\"}}{{media image}}\nWrite a description of this image of about 150 words. Return only a JSON object with exactly one key, description, holding the text, and no other keys, even when the image does not match what was asked.",
    "variables": [
      {"name": "image", "type": "image", "purpose": "source", "required": true,
       "description": "The image, supplied by the analyze-image node."}
    ],
    "produces": "json",
    "output": {"schema": {"type": "object", "properties": {"description": {"type": "string"}}, "required": ["description"], "additionalProperties": false}}
  }
}
```

Every `{{name}}` in the body must be declared in `variables`. A media variable (`image`, `video`, `audio`, `file`) is placed with `{{media name}}`; `{{role "system"}}` starts a system message; `{{#if x}}…{{/if}}` and `{{#each xs}}…{{/each}}` work as in Handlebars.

Call `preview_prompt_publish` before `publish_prompt`. A `minor` or `patch` bump publishes from chat. A `major` bump (a required variable added or removed, a type changed) is published by the user from the prompt page: save the draft, then give them the link `/prompts/<promptId>` and stop.

## Wiring it into a node

```json
{"op": "update_node", "node": "<id>", "settings": {"prompt": {"promptId": "image-description-150", "range": "^1"}}}
```

Bind the current major (`range` `^<major>`) unless the prompt's `labels` show the one the user wants (`{"promptId": "<slug or id>", "label": "production"}`). The node's `variables` setting maps any other variable the prompt declares, for example `{"asset_name": "{{nodes.trigger.output.assetId}}"}`; do not map the variables the node supplies itself (its manifest's `suppliedVariables`; for `analyze-image`, `image`). Check with `validate_prompt_binding`, passing the variable names you map plus the supplied ones.

Validation codes: `PIPE_018` the prompt, label or range does not resolve; `PIPE_019` the node maps a variable the prompt does not declare; `PIPE_020` a required variable is not mapped; `PIPE_021` the node's model cannot run the prompt (for example it needs an image and the model takes text only).

Avoid the character pairs dot-dot-slash and dot-dot-backslash in prompt text and in anything you send to a tool (write an ellipsis as one character, …): the API's firewall reads them as a path-traversal attack and refuses the request.

When the answer is written to `descriptive.base`, the object may hold only `description` and `tags`. A model that adds a key of its own (a `note` when the image does not fit the request) makes the write fail, so the prompt must forbid other keys.
