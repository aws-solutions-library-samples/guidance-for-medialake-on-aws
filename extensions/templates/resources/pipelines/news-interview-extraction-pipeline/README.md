# News Interview Extraction Pipeline

Consumer of the native speech diarization producer: once an asset has both its viewing proxy and the speech.diarization namespace, reads the pinned diarization transcript, partitions it into interviews with an asynchronous long-context model, and materialises the interview knowledge graph — participants, mentioned people, topics, organisations and spoken locations — plus the editorial.interviews lane. Diarizes nothing itself.
