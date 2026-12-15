# Parse Screenplay

Reads a screenplay — Fountain, or Final Draft (FDX) — and writes its narrative graph
through the Entity Service's OMC-JSON import (`POST /entities/import/omc`):

- a **narrative scene** per scene: the heading as written, its scene number, INT/EXT and
  time of day (normalised to the catalog vocabularies) and a synopsis from the first
  action paragraph;
- a **character** per speaking role (cue extensions such as `V.O.` and `CONT'D` removed);
- a **narrative location** per story place — the part of the heading before the first
  ` - `, so every room of a house is one place;
- the `features-character` and `set-in` links, and `part-of-production` to the feature or
  episode given as **Feature or Episode**.

Identities are anchored on that production (else on the script asset) and the script's own
scene numbers, so importing a revised draft converges on the same entities instead of
duplicating them. **Import** `dry_run` reports what would be written and stores nothing;
`off` only parses.

The node also stages the parsed screenplay — every scene's dialogue in order, with the
entity id each scene landed on — for [Align Script to Cut](../script-align/README.md).

Requires the **OMC Narrative Package** template: without its scene types the node fails
and says so. PDF scripts are not read.
