- **entities:** The seeded `portrays` relationship type is withdrawn and archived on the next
  deploy. A portrayal is now a `depicts` link from a `person` (or an asset, such as a puppet or a
  rig) to a `character` entity; the platform stamps `depictionType: portrayal` and the on-screen
  credit moves to the `creditedAs` edge field. Existing `portrays` links are not migrated:
  re-create them as `depicts` links after upgrading.
- **entities:** `person.identityKind` accepts only `unknown_recurring_identity` and
  `human_person`. Re-create any person recorded as `fictional_character` or `animated_character`
  as a `character` entity, and link the people who play it with `depicts`. Faces, evidence,
  promote, verify, merge and keep-distinct decisions now refuse `character` and
  `narrative-location` entities with `ENT_NOT_AN_IDENTITY`, and the face-review form no longer
  offers a character kind.
- **assets:** Assets registered before this release carry no `filename` or `clip-name`
  identifiers, so the OMC Narrative Package's Import Edit Decision List pipeline reports clips
  among them as unresolved. Before importing an EDL that uses such clips, give each one its name
  with `PUT /assets/{assetId}/identifiers`, for example
  `{"identifiers": {"clip-name": ["A001C003"], "reel": ["A001"]}}`.
- **entities:** A real place a production uses is a new built-in type, **Production Location**,
  with its own page. It can sit inside a tracked `location` through `part-of`.
