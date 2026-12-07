# Prompts for pipeline nodes

A node that calls a model (`analyze-image`, `generate-text`, and others with a `prompt` setting) reads its instructions from a prompt in the Prompt Service.

## Choosing one

Call `list_prompts` (for an image: `category=vision`, `status=active`). For each candidate, tell the user its name and what it asks the model for (read `get_prompt_draft` when the summary is not enough). A prompt with no `latestPublishedVersion` cannot be used yet. Ask the user to choose one, or to create a new one.

## Creating one

Show the user the full text first. Then `create_prompt`, then `publish_prompt` with the prompt's `promptId` (both pause for the user's approval). An image description prompt for `analyze-image`:

```json
{
  "name": "Image description (150 words)",
  "slug": "image-description-150",
  "description": "A ~150-word description of an image, as JSON {description}.",
  "draft": {
    "category": "vision",
    "modalityIo": {"input": ["text", "image"], "output": ["json"]},
    "segments": [
      {"segmentId": "role", "role": "system", "contentType": "text", "order": 0,
       "templateBody": "You describe images accurately. Describe only what you can see."},
      {"segmentId": "image", "role": "user", "contentType": "image_ref", "order": 1,
       "templateBody": "{{image_url}}"},
      {"segmentId": "task", "role": "user", "contentType": "text", "order": 2,
       "templateBody": "Write a description of this image of about 150 words. Return only a JSON object with exactly one key, description, holding the text, and no other keys, even when the image does not match what was asked."}
    ],
    "slots": [
      {"name": "image_url", "type": "string", "sourceBinding": "tool_output", "required": true,
       "description": "The image, supplied by the analyze-image node."}
    ]
  }
}
```

## Wiring it into a node

```json
{"op": "update_node", "node": "<id>", "settings": {"prompt": {"promptId": "image-description-150", "alias": "latest"}}}
```

Use alias `latest` (set by every publish) unless the prompt's `aliases` show the one the user wants. The node's `slots` setting maps any other slot the prompt declares, for example `{"asset_name": "{{nodes.trigger.output.assetId}}"}`; do not map `image_url`, which `analyze-image` fills itself. Check with `validate_prompt_binding` and the slot names you supply plus `image_url`.

Validation codes: `PIPE_018` the prompt or alias does not exist; `PIPE_019` the node maps a slot the prompt does not have; `PIPE_020` a required slot is not mapped.

Avoid the character pairs dot-dot-slash and dot-dot-backslash in prompt text and in anything you send to a tool (write an ellipsis as one character, …): the API's firewall reads them as a path-traversal attack and refuses the request.

When the answer is written to `descriptive.base`, the object may hold only `description` and `tags`. A model that adds a key of its own (a `note` when the image does not fit the request) makes the write fail, so the prompt must forbid other keys.
