- **pipelines:** Eight new nodes let a pipeline work with assets, entities and people:
  `search-assets` (run a saved search profile), `find-assets` (find assets by checksum, storage
  location or identifier), `get-asset` (read assets, metadata and representations),
  `set-asset-state` (archive, unarchive, trash, restore, or remove a representation),
  `add-asset-comment`, `send-notification` (to people, teams and the person who started the run),
  `get-entity` and `vector-search`. They act as the pipeline, not as the person who started it,
  across the whole tenant. A comment shows the author "Pipeline: <pipeline name>". Anyone who can
  edit a pipeline can therefore make it search every asset, trash assets or delete representation
  files for good. Every node that acts on assets picks them the same way: `items`, `scope` (`asset`
  is every file of the asset, `representations` is chosen files), `purposes` and
  `representation_ids`. With `representations`, a setting you type beats what an item carries, and
  an item beats the node's built-in default: the node's `representation_ids`, then its `purposes`,
  then the item's own file, then the item's purposes, then the default. An `items` setting that is
  given but empty means nothing to act on, and the node does not fall back to the run's own asset.
  The same holds when the step before it passed on an empty `items` list or a batch that produced
  nothing (or whose `produced` is not a list). A list filter that is given but empty
  (`vector-search` `asset_ids`, `search-assets` `purposes`, `get-entity` `entity_ids`, `find-assets`
  lookups) matches nothing; not set, it is no filter. `search-assets` fails when it names a profile
  the search did not use. `search-assets` fails a step whose result is too big to pass on and tells
  you to lower `limit`. `set-asset-state`, `get-asset`, `add-asset-comment`, `set-storage-tier` and
  `retrieve-offline-media` fail a step with nothing to act on unless you turn `fail_when_empty` off.
  A retried step does not repeat a comment, a notification or a storage move, and each pass of a Map
  acts once.
- **pipelines:** `set-storage-tier`, `request-download` and `retrieve-offline-media` now use these
  asset-picking settings, and their old item settings are gone: `include_derived` on
  `set-storage-tier` (use `scope: asset` for every file) and `representation_id` on
  `retrieve-offline-media`. All three default to scope `representations` and the source file.
  `set-storage-tier` loses no item: its `item_count` is `queued` + `already_in_class` +
  `already_readable` + `pending` + `refused_count`, where `pending` is what a real run's bulk has
  not decided yet, and an item whose representation is not on its asset is refused.
  `retrieve-offline-media` now fails when the settings pick more than one representation; use Map
  Items for several. Update each pipeline that holds one of these nodes and redeploy it (`POST
  /pipelines/{id}/deploy`); until then its settings are not read. The installed
  `batch-download-pipeline` template already uses the new settings. A setting that is a switch is
  now read strictly: the text `"false"` is off, and a value that is not true or false fails the
  step.
- **tenants:** Two limits bound these nodes and are changed with `PATCH /tenants/{id}/settings`,
  with no deploy and no screen: `pipelineMaxItemsPerStateChange` (1 to 500, default 100, the most
  assets one `set-asset-state` or `add-asset-comment` step may change) and
  `pipelineMaxNotificationRecipients` (1 to 200, default 50, the most people one `send-notification`
  step may reach). A node's own `max_items` or `max_recipients` can only be lower. Over the limit
  the step fails and nothing is changed. These are limits of the nodes: a direct call to the asset
  or notification routes does not read them.
- **notifications:** `POST /notifications/send` takes `recipientUserIds` and `recipientTeamIds` (and
  an optional `maxRecipients`, 1 to 200) in place of `recipientUserId`; a request with the old field
  is refused. It sends once to each person and answers `{results: [{userId, outcome}]}`, where
  `outcome` is `delivered`, `filtered` or `not_found`. More people than the limit answers `422` and
  sends nothing. The new type `pipeline_message` has its own switch in notification preferences.
- **assets:** `POST /assets/{id}/representations/{repId}/remove` deletes one representation for
  good, with `expectedRev`. It refuses `source/original`, a file in a connector's own storage, and
  an asset that is trashed, archived or under a hold. The permission is
  `assets.representations:remove`. Its files are deleted shortly after the call, not during it: each
  committed remove records them, and only a recorded remove deletes files. `POST
  /assets/{id}/comments` accepts `idempotencyKey` (a retry returns the first comment) and, from
  service callers only, `authorLabel`.
