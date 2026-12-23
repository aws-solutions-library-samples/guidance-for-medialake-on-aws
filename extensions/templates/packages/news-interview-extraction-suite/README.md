# News Interview Extraction Suite

Installs Transcription & Diarization plus the interview extraction consumer. The producer registers durable managed WebVTT captions and a rich JSON transcript before its final completion summary; the consumer resolves the registered `text/transcript` representation, partitions it with an asynchronous long-context model, and populates interviews, participants, mentioned people, topics, organisations, spoken locations, and the Interview Entity Page. Nothing external is named at import. This suite is mutually exclusive with the Native Speech Diarization Suite and News Persona Package — install one. It also installs the Analysis Audio Pipeline: Transcription & Diarization starts when the asset's analysis WAV is registered — which that pipeline does once per asset after the default pipeline registers the audio proxy — or by hand, and makes its speech copy from the WAV.

Each participant's stated `role` is written on its `has-participant` links (pipeline 1.1.0, Participants 2.0.0), so a person's page shows who they were in each interview.

Organizations and topics open on the Organization and Topic Entity Views. The package installs the relationship types those pages bind (including Key Entities, which only the live source package writes); a section with no links hides itself.
