- **entities:** A link is refused when its metadata carries a key its relationship type does not
  declare (`422`, code `ENT_EDGE_METADATA_INVALID`). The message names each unknown key and lists
  what the type accepts. A writer that sent `rol` instead of `role` used to get a success and an
  empty Role cell on the page. This is a breaking change for anything that writes links: the API,
  inline links on a new entity, batches, the OMC import, pipelines and your own templates must send
  only fields the relationship type declares, plus the keys every link may carry (`startTime`,
  `endTime`, `startDate`, `endDate`, `parts`, `guestStartTime`, `positionIdentity`, `sourceAssetId`,
  `hourAssetId`, `live`, `confidence` and `evidenceModality`). A type whose field list is not yet
  known to the service is not checked. The snake_case spellings `start_time`, `end_time`,
  `start_date`, `end_date` and `guest_start_time` are no longer read from a link; use the camelCase
  keys.
- **templates:** The relationship types now declare the keys the shipped pipelines send.
  `has-participant` gains `speakerId`, `nameSource` and `overlapSeconds`; `mentions` gains
  `itemKind`, `itemTitle` and `via`; `part-of-story` gains `assignedBy` and `evidence`;
  `possibly-same-story` gains `reason`, `score`, `proposedBy`, `proposedAt`, `sharedEntityIds`,
  `failedCheck` and `evidence`; `has-key-entity` gains `entityKind`. The `nameSource` list also
  accepts `lower_third`, `web_search`, `confirmed`, `own_turn` and `transcript`.
- **entities:** When the link dialog is refused for its metadata, it shows the service's message
  (which field, what it accepts) instead of a generic failure.
