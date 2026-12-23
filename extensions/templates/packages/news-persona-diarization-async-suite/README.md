# News Persona Diarization Async Suite

Imports the interview knowledge graph — the interview, topic and organization entity types and the five relationship types that connect them to people (seeded), mentioned people, topics, organisations, spoken locations and the source asset — together with the extraction prompt and an ASYNCHRONOUS pipeline that diarizes an ingested video through a state machine YOU name at import, partitions the whole transcript with a long-context model, and populates that graph for every interview it finds.

Each participant's stated `role` is written on its `has-participant` links (pipeline 1.1.0, Participants 2.0.0), so a person's page shows who they were in each interview.

Organizations and topics open on the Organization and Topic Entity Views. The package installs the relationship types those pages bind (including Key Entities, which only the live source package writes); a section with no links hides itself.
