# Map Items

Chunk-first Map/Reduce over a collection (Inline mode). Prepare splits the resolved items into immutable S3 chunks and writes a map-run manifest; an Inline Map runs the referenced processor node once per chunk (bare chunk indexes in state, payloads in S3); finalize applies the failure policy and reduce strategy (manifest always; optional concat, merge, stats). Caps: 1,000 chunks by default, 5,000 absolute with a validated history budget; max_concurrency 1-40.

## Reading the results

With **Concatenate** each chunk's `results` list is joined in chunk order; with **Merge** each chunk's `results` object is merged (a later chunk wins a key). A combined result of at most 1,000 entries is also on the step output as `results`, so a following step reads it as `{{nodes.<alias>.output.results}}`. A larger result sets `results_inline: false`; read it from `reduce_uri`.
