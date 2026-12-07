# Music Identification

Which recording plays, and when — one span per identified piece of music, with its title, artist and album, on the asset's timeline. The lane the Music Compliance Pipeline's identification step writes (`audio.music-identification`). Import this before importing that pipeline.

Unlike the Music Detection lane, this one is searchable: it nominates `title` and `artist` as text fields, so a search for a track or an artist finds the spans where it plays across the library — the question music clearance asks. Spans are not coalesced; each identified cue is its own retrieval unit.

The lane also declares the scores and match flags the identification step writes, so search can filter on them:

| Field | Type | Written |
|---|---|---|
| `musicIdentified` | boolean | on every span: `true` when the span is written as an identified recording |
| `detectionConfidence` | number, 0–1 | when the model scored the music detection |
| `identificationConfidence` | number, 0–1 | when the model matched a recording (it scores only its matches) |
| `matchDropped` | boolean | only on a match scored below the pipeline's `min_identification_confidence`, which is written as unidentified music |
| `identificationThreshold` | number, 0–1 | with `matchDropped`: the threshold the match fell under |

To filter on them, add them as facets to a search profile (Settings, Search): a range control for the three numbers, a value control for the two booleans. Use "has a value" on `matchDropped` to list the matches that were set aside.

The identification step also writes three cue-sheet keys this schema does not declare (`recordLabel`, `releaseDate`, `isrc`). They are stored and validate, but are neither searchable nor filterable until they are declared as fields.
