# Scenes

An asset contains a given scene.

Shaped on Contains Interview, which is the same claim one granularity up. `part-of` could
not carry it: that type declares `sourceTypes: [season, episode, event]`, so an asset
cannot be a `part-of` source — and widening it would make "part of" mean both structural
containment in a programme hierarchy and temporal containment in a file, which is the
distinction the ontology exists to make.

`one_to_many`, because a scene belongs to the asset it was cut from. The same scene
recurring in a clip reel is a different scene entity with its own boundaries, not this one
appearing twice.
