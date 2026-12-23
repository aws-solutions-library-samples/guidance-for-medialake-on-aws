# News Persona Diarization Async Pipeline

Diarizes an ingested video through an external state machine you name at import, writes the transcript back onto the asset, then partitions the whole transcript into interviews with an asynchronous long-context model and materialises the interview knowledge graph — every interview, its participants, mentioned people, topics, organisations and spoken locations, and the edges tying them to the source asset.

Since 1.1.0 the pipeline writes each participant's stated `role` (free text, such as a job title) onto its `has-participant` links, next to `speakerId` and `nameSource`. A participant the extraction gave no role writes nothing. It needs Participants 2.0.0 (`role` replaced the `participantRole` enum), which the packages that install the pipeline floor.
