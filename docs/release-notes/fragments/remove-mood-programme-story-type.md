- **schema:** The `mood` field is removed from the catalog and from the scene segment schema.
  Nothing wrote it and nothing read it.
- **pipelines:** Programme segment rows in the routed lower-third interview pipeline now carry a
  story type: the segment's kind (programme frame, monologue, clip, untyped or no speech).
  Before, the story type was read from a value no step produced, so it was always empty. The
  story type names for headlines, market recaps, summaries, breaks and promos are removed, as
  nothing writes those values. Re-import the news persona package to pick this up.
