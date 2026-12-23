# OMC Narrative Package

The MovieLabs OMC production model: features, narrative and production scenes, shoot days,
the contracts that join them, the slate namespace and a scene lane, with a page for each type.

It builds on the narrative plane every deployment seeds — `narrative-location`, `character`,
`production-location` and the `depicts` contract — so a story place, a role and the real
places that stand in for them exist before anything is imported, and this package adds the
production that realises them.

| Type | OMC | Page |
|---|---|---|
| `feature` | Creative Work | scenes in script order, shoot days, cuts and assets |
| `narrative-scene` | Narrative Scene | where it is set, who and what is in it, how it was shot |
| `production-scene` | Production Scene | the production locations it uses on a map, its shoot days, what is on set, its takes |
| `shoot-day` | Shoot Day context | the call sheet facts and the scenes scheduled on it |
| `narrative-object` | Narrative Object | the scenes it is in, the characters who need it, the props and models that stood in for it |
| `narrative-wardrobe` | Narrative Wardrobe | (generic page) |
| `production-object` | Production Object | (generic page) |
| `costume` | Costume | (generic page) |
| `production-set` | Production Set | where it is built on a map, the story places it stands in for, the scenes shot on it |

Once production scenes are linked to the narrative scenes they `represents`, the production
locations they `uses-location` (or the sets they `uses-object`) and the shoot days they are
`scheduled-on`, the Entity Service derives `production-location —depicts→ narrative-location`
(and `production-set —depicts→ narrative-location`) edges from them, so the narrative
location's page maps the real places without anyone linking them by hand.

A production location (OMC Production Location) is the production's record of a real place:
its own address and point, who to call, what the permits allow, when it is available and how
to get in. It is a system type with its own page, which shows what it stood in for and the
scenes, shoot days and sets there. It is not a general `location`: a general place page shows
none of this, and a production location can name the place it sits in (`part-of`).

Three pipelines put a screenplay to work: **Import Screenplay** writes its narrative graph;
**Align Screenplay to Cut** also places each scene on a cut from its dialogue
(`structure.scenes`); **Align Screenplay to Cut with Vision** adds a TwelveLabs Pegasus pass
that places the scenes with no dialogue from the picture (`placementMethod: vision`). Only
the last calls a model, and only when it is run: Pegasus 1.5 on Amazon Bedrock by default,
which needs no API key (its `pegasus_model` variable can name the TwelveLabs platform
instead).

A fourth ties a cut to its camera originals: **Import Edit Decision List** reads the cut's
CMX3600 EDL and links the cut to every source clip it uses (`DERIVED_FROM`, one edge per
clip, carrying the events that use it), finding each clip by its clip name, file name or
reel. A name no single asset carries is reported, never guessed.

An OMC-JSON export can be imported with `POST /entities/import/omc` (dry run first). It reads
creative works, narrative and production scenes, narrative and production locations,
characters, participants, narrative objects and narrative wardrobe, and the Context and
Depiction relationships between them. OMC-JSON 2.8 has no Production Object, Costume or
Production Set class — it describes a physical prop or costume as an `Asset` by functional
type — so those three types are linked by hand or by a pipeline, not imported.

From 1.1.0 the Feature Entity View (^1.1.0) gives the Narrative scenes table columns: the scene number, inside or outside, time of day and synopsis.
