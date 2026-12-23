- **schema:** The schema model is rebuilt, and an existing environment is not upgraded in
  place: there is no data migration, so destroy the environment and deploy it again. Profiles,
  mounts, axes and compositions are removed, with their routes. A block now has versions of the
  form `MAJOR.MINOR.PATCH`: you edit one draft and publish it, and the service picks the bump
  (removing or renaming a field, adding a required field or closing a block is a major; adding
  an optional field or opening a block is a minor). A block is closed unless you open it. A
  closed block refuses keys it does not name; an open block keeps them as loose fields. Only a
  named field with an index flag is searchable, filterable or sortable; flags can be turned on
  later and cannot be turned off. A block says what it applies to (media types, file purposes or
  entity types) as a setting, and a tenant extends a system type with its own block. Copying a
  system block makes a tenant's own fork. Only a block or field that was never published can be
  deleted; a published one is deprecated and archived.
- **assets:** Every metadata write is checked. A write to a namespace that has no schema block
  is refused with `422 METADATA_NAMESPACE_NOT_GOVERNED`, to one with no usable version with
  `422 METADATA_NAMESPACE_NO_USABLE_MAJOR`, and while the schema service cannot answer with
  `503 SCHEMA_UNAVAILABLE`; nothing is stored. Values are checked against the newest live
  version of the block, and each stored value records the version it was checked against.
  Pipelines that ship with Media Lake now send camelCase keys, and seven namespaces that had no
  block have one. If you write metadata from your own pipeline or integration, create a block
  for its namespace first and send the keys the block names.
- **templates:** A pipeline names a metadata namespace by the name its schema block claims
  (for example `analysis.content-routing`). A `{{ref:...}}` to the schema is the block's id, not
  a namespace, and a write or a trigger that used one no longer works. The shipped pipelines
  that did (Content Routing, the routed lower-third consumer, Default Transcription, Sports
  Review) now name the namespace, and Scene Extraction — Routed no longer asks for
  `content_routing_namespace_id` at import.
- **schema:** Seven shipped segment blocks are open, because the nodes that write them add
  their own detail beside the named fields: `appearances.people`, `audio.lyrics`,
  `audio.music-identification`, `audio.song-structure`, `editorial.interviews`,
  `editorial.stories` and `structure.scenes`. The detail is stored and returned but not
  indexed. `audio.speaker-turns` stays closed and names four more fields (`sourceSentenceCount`,
  `sourceSentenceIds`, `language`, `translated`).
- **assets:** Embedded and technical metadata now belong to each file. The asset shows the
  values of its source file, and `GET /assets/{id}/representations/{repId}/metadata` reads one
  file. These values are read-only: an asset-level write to `technical.*` or `embedded.*` is
  refused with `422 METADATA_NAMESPACE_WRONG_SCOPE`. The technical search fields are renamed to
  match the blocks (`duration_seconds` is `duration`, `file_size_bytes` is `fileSize`,
  `bit_rate` is `bitrate`, `frame_rate` is `frameRate`, `sampling_rate` is `sampleRate`, and
  `format` is `container` or `codec`); update saved searches and integrations that name the old
  fields.
- **collections:** A collection type binds a schema namespace and no longer names a major;
  the route that moved a collection to a newer major is removed.
- **auth:** The API authorizer always requires a verified service identity for
  service-to-service calls. The setting that turned this off, and the one-time stack that
  migrated to it, are removed.
