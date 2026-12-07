# News Persona Diarization Async Pipeline

Diarizes an ingested video through an external state machine you name at import, writes the transcript back onto the asset, then partitions the whole transcript into interviews with an asynchronous long-context model and materialises the interview knowledge graph — every interview, its participants, mentioned people, topics, organisations and spoken locations, and the edges tying them to the source asset.
