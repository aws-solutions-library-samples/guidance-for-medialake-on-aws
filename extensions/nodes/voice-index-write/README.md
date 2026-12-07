# Prepare Voice Index Write

Shapes labelled sentence voiceprints into the envelope Store Embeddings consumes, so they land in the speaker voiceprint index through the route layer. It SHAPES rather than writes: Store Embeddings owns vector writes and is the only node that knows the route layer exists, and the route indirection is what lets a physical index move without editing every producer. Adds three things neither upstream has — the join of voiceprints to speaker labels (BY ID; a positional join mis-attributes every vector after the first gap, and gaps are normal), the 'speaker' family tag that routes these to the voiceprint index rather than the audio CONTENT index, and the identity metadata. Does NOT invent a person_id: binding a voice to an identity is the entities domain's decision, and a provisional link written here would be indistinguishable from a confirmed one.

## Inputs

- `voiceprints` — any. Cluster Speakers' labelled rows, with the voiceprints arriving from Collect Voiceprints by reference.

## Outputs

- `output` — any. vectors in the inline shape Store Embeddings reads, each tagged speaker/clip and carrying tenant_id, asset_id and speaker_id. Plus the voiceprints that were skipped and why.

Runs as `lambda`.
