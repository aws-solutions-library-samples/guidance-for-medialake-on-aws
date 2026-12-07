# Story

Story segments over the timeline, each pointing at the story entity it belongs to.

2.1.0 colours rows by `storyRef` and orders the lane after the interview lane. The live
pipeline writes one band row per story (`kind: "story"`) and one row per part (`kind: "part"`,
`partKind`, `partEntityId`).

2.2.0 colours rows by `storyEntityId`, the story entity id as a plain string. `storyRef` is a
`reference` field, whose value is an object and cannot hold an entity id, so the live pipeline
leaves it unset and writes the id in `storyEntityId` on every band and part row.
