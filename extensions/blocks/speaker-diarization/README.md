# Speaker diarization

Embed voices, cluster them into speakers, and build the diarization output — who spoke when, ready for metadata or a lower third.

Made of: `voice-embed → cluster-speakers → build-diarization-output`.

A block is authoring vocabulary: dropping it places these nodes with their connections and the values they read from each other; the Step Function compiles them exactly as if placed one at a time.
