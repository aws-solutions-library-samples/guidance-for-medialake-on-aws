- **templates:** The `has-participant` relationship type is version 2.0.0. Its `participantRole`
  field (a fixed list) is replaced by the free-text `role` field that `features-organization`
  and `affiliated-with` already use. Page designs and integrations that read `participantRole`
  must read `role`. The news interview and news persona pipelines and the live reconcile node
  now write each participant's stated role onto the link; links created before the upgrade have
  no role until their source is analysed again.
- **templates:** The news interview extraction suite, the news persona package and both news
  persona diarization suites now install the organization and topic entity pages, with the
  relationship types those pages bind (`has-key-entity`, and for the diarization suites the Story
  entity type and `features-organization`).
- **entities:** Each row of `GET /entities/{entityId}/sections/relationships` carries `linkedBy`
  (who made the link), and an entity page that shows who linked a row shows that name instead
  of an id. Links written before the upgrade show "Author unknown" until the entity read plane
  is rebuilt. The same route takes `targetFields`, a list of field names of the linked entity,
  and returns their values on each row as `counterpart.fields`.
- **entities:** A page design's relationship table draws the columns listed in
  `relationshipProfile.tableColumns`. A table with no list draws one column per `edgeFields`
  entry, as before, but no longer adds a "Linked" column: list a column with source `linked` to
  keep it. A column that names a field no linked type has is refused when the design is saved
  (`ENTITYVIEW-049`).
