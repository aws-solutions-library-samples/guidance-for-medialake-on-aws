# Scene Entity View

Entity Page for Scene — the source video cued to the scene's in-point, the scene's
prose and attributes, then its cast, its asset and the relationship graph.

Shipped by the Episodic Scene Extraction Suite. Without it a scene
resolves to the Generic Fallback View, because a type with no configured page
gets `rung: "fallback"` and the legacy detail screen.

The header player cues from the asset → scene edge's `startTime`, which
`episodic-scene-extraction-pipeline` writes. The cast section lists the people the
pipeline's face branch recognised in the scene, and is empty when it named nobody.
