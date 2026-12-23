- **prompts:** Prompts are now one body with typed variables and semantic versions, replacing
  the form of named JSON fields (`imageSlot` and numeric versions). The shipped prompts, the
  prompt-using nodes (`agent-task`, `analyze-image`, `analyze-shot-window`, `analyze-text`,
  `analyze-video`, `content-routing-classify`, `generate-text`, `read-lower-thirds`,
  `update-asset-metadata`, `update-entity-metadata`) and the shipped pipeline templates all use
  the new shape and ship at 1.0.0. Pipeline nodes bind a prompt to a major range, a label or an
  exact version.
- **prompts:** Prompts written in the earlier shape (`PUT /prompts/{id}/draft` with `fields`, or
  `imageSlot` bindings) are not read. There is no migration: re-create them in the editor or
  import a `body.yaml` exported from a template.
- **permissions:** Grant `prompts:publish` and `prompts:execute` to the roles that publish or run
  prompts; `models:invoke` to run a model from the playground or chat, and
  `models:disable_safety` to turn a model's safety checker off. The permission editor lists them
  under Prompts and Models.
- **config:** Reference libraries (voice, character, style collection types) and the
  cost-confirmation threshold are off by default and are switched on per tenant in
  **Settings → General → Reference libraries and run costs**.
