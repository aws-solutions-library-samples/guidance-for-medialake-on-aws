# Social Reframe on Collection

The automated form of Social Reframe. Import it with the id of a collection — create one for
the purpose, "Social Reframe — Test" say — and every video (or video segment) added to that
collection is rendered at 9:16, 1:1 and 16:9 (centre crop, 1080) and registered on the asset
as `proxy/reframe`. Nothing else is affected: the default video pipeline keeps making the
viewing proxy, and assets outside the collection are not encoded.

A segment added to the collection is reframed as a segment: the trigger declares
`asset_segment`, so the run's subject is the segment and the MediaConvert job is clipped to its
time window; a whole asset is reframed whole.

Why a collection and not every ingest: three extra encodes per video is a real cost, and a
collection is the simplest thing a person can add to, remove from, and audit. Change the
ratio set or framing on the canvas; the `reframe` block is plain configuration here.

The optional `custom_aspect_ratios` import variable adds custom W:H ratios (for
example `5:7`) alongside the three presets.
