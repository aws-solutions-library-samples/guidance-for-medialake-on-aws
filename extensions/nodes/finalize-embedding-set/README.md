# Finalize Embedding Set

Writes an EmbeddingSet's single readiness transition (Playback spec section 7.1) after a Map/Reduce embedding run. Reads the map-items finalize output (outcome, chunk accounting), decides ready vs failed honestly (ready requires a complete map with every expected chunk accounted for), and reports the vector count. A redriven finalize that finds readiness already written treats it as the idempotent case, not a failure.
