- **pipelines:** Ten new nodes act as the pipeline, across the whole tenant:
  `place-asset-hold` (a `retention` or `investigation` hold with a reason; `legal` and
  `compliance` stay a person's call), `remove-asset-relationship`, `set-share-link` (make, reuse
  or revoke an asset's share link), `set-entity-state` (archive, trash or restore entities),
  `remove-entity-relationship`, `resolve-team-members`, `start-connector-sync`, `detect-objects`
  (object detection or labels on images through a vision model), `generate-audio` and
  `generate-video`. Each acts on whole assets or entities, reports what `changed`, what was
  `unchanged` and what was `refused` with a code, and has a `dry_run` that writes nothing. Anyone who
  can edit a pipeline can therefore make it place holds, share assets, trash entities, start
  syncs or spend on generation.
- **pipelines:** A pipeline can place a hold but never release one: only a person releases a hold.
  A hold from a pipeline is the same hold on every run of that pipeline for that asset and kind,
  so re-runs do not add holds. When a person releases it, the next run places it again. A
  pipeline never fills the last 5 of an asset's 20 hold slots: an asset with 15 or more holds is
  refused with `HOLD_SLOTS_RESERVED`.
- **pipelines:** `set-share-link` creates links only when the tenant turns them on, and every link
  it makes expires. It reuses its own live link when enough time is left (by default 24 hours, or
  half the expiry when that is less), and revokes only links the pipeline made. No route opens a
  share link yet, so a link made by a pipeline is a record until one does. A pipeline link takes
  no password.
- **pipelines:** `start-connector-sync` must say `count` or `copy`; there is no default. A run that
  a connector's own ingest started does not sync that same connector, and a pipeline that listens
  for a connector's ingests and copy-syncs the same connector is refused at deploy
  (`PIPE_SELF_LOOP`). A sync already running is reported on its own output, not as a failure.
  A pipeline can start a copy sync on every run; one sync runs at a time per connector.
- **pipelines:** `service-event-trigger` can start a pipeline on review events (`ReviewCreated`,
  `ReviewSubjectDecided`, `ReviewChangesRequested`, `ReviewSlaBreached`). A pipeline is never
  started by a review it opened itself. Validate and deploy warn (`PIPE_SELF_REVIEW`), without
  refusing, when a pipeline both reacts to review events and opens reviews.
- **pipelines:** `generate-audio` and `generate-video` spend money on each call. A run may start at
  most `pipelineMaxGenerationsPerRun` generations (default 5), counted by the Models Service for
  calls from pipelines, so a retry, a Map or a node setting cannot pass it. Runs started by
  `invoke-pipeline` or `requeue-self` count against the run at the top of the chain, so child runs
  do not each get their own limit. The platform finds the top run from the parent run's own
  record; a node does not name it. Every node now also sees the run that started it
  (`parent_execution_id`, `parent_pipeline_id`, empty for a run nothing else started) and the
  top run (`root_execution_id`, the run's own id when it is the top). A child whose parent has
  no recorded top run is not started. Over it the call answers `429 RUN_GENERATION_LIMIT` and makes
  no job. A lowered limit takes up to a minute to apply. `generate-audio` makes 10 seconds when no
  duration is set. `detect-objects` sends at most `pipelineMaxVisionItemsPerStep` images per step
  (default 100); each pass of a Map is its own step. If the model service fails after some images
  were sent, the rest are reported `refused` with `NOT_SENT_ROUTE_ERROR` instead of failing the
  step.
  `generate-video` needs an active video model, set on the step or through the
  `default-video` alias; Bedrock in us-east-1 offers no video generation model today.
- **models:** An audio or video generation call from a pipeline must name the pipeline it signed
  for, or it is refused with `403 PIPELINE_MISMATCH`. Other model jobs from pipelines are not
  checked this way. `POST /models/test` refuses pipelines with `403
  NOT_FOR_PIPELINES`. Duration and count fields inside `options` on audio and video generation are
  dropped; use the request's own fields.
- **pipelines:** The `image-metadata-extract` and `agent-workflow` nodes are gone. Use
  `image-metadata`; `agent-workflow` never ran. The installed `product-shot-enrichment` template
  already uses `image-metadata`. Every node in the editor's palette can now be placed.
  `audio-normalize-fargate` now runs the same code as `audio-normalize`.
- **tenants:** Four new settings, changed with `PATCH /tenants/{id}/settings`:
  `pipelineShareLinksEnabled` (default off), `pipelineMaxShareLinkHours` (1 to 8760, default 168),
  `pipelineMaxGenerationsPerRun` (1 to 50, default 5) and `pipelineMaxVisionItemsPerStep` (1 to
  1000, default 100). The share link switch and hour limit bind the node only; a direct call to
  the share link route does not read them yet.
- **assets:** `POST /assets/{id}/share-links` takes `idempotencyKey` (the same key returns the first
  link with `200`) and, from services only, `pipelineId`. A service must send `expiresInHours`, and
  any caller's expiry must be at least 1 hour. Links now carry `pipelineId`. Two writers at once no
  longer drop a link. `POST /assets/{id}/holds/{holdId}/release` refuses services with `403
  HOLD_RELEASE_HUMAN_ONLY`, and a hold's `reference` may be 512 characters.
- **connectors:** A sync started while another runs answers `409 CONNECTOR_SYNC_RUNNING` (the message
  is unchanged) and leaves no empty history row. `POST /connectors/{id}/sources/{ref}/sync` now
  reads `mode` like the connector-wide route, so a `count` of one source no longer copies.
- **entities:** An unattended archive, promote, verify or merge while unattended identity changes
  are off answers `403 UNATTENDED_IDENTITIES_OFF` instead of `FORBIDDEN`. The message is unchanged.
- **reviews:** Review events now name the pipeline and run that opened the review
  (`pipeline_id`, `workflow_execution_id`, empty for a person's review). `ReviewCreated`,
  `ReviewChangesRequested` and `ReviewSlaBreached` also name the asset when the review has
  exactly one.
- **models:** `POST /models/vision` accepts `callerContext`, so a pipeline can call it.
- **permissions:** The pipeline identity may now place holds, trash and restore entities, start and
  retry connector syncs, and list team members. It still cannot purge assets or entities, decide
  or assign reviews, or administer collections.
