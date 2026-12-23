# News Interview Extraction Pipeline

Consumer of the native speech diarization producer: once an asset has both its viewing proxy and the speech.diarization namespace, reads the pinned diarization transcript, partitions it into interviews with an asynchronous long-context model, and materialises the interview knowledge graph — participants, mentioned people, topics, organisations and spoken locations — plus the editorial.interviews lane. Diarizes nothing itself.

Since 1.1.0 the pipeline writes each participant's stated `role` (free text, such as a job title) onto its `has-participant` links, next to `speakerId` and `nameSource`. A participant the extraction gave no role writes nothing. It needs Participants 2.0.0 (`role` replaced the `participantRole` enum), which the packages that install the pipeline floor.
