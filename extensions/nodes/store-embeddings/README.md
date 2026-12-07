# Store Embeddings

Writes embedding vectors to the tenant's vector indexes through the vector route layer, routing each embedding family to its own index. Marengo returns visual, audio and transcription vectors sharing the same time ranges from one invocation; this node splits them by family rather than writing all of them into one index. Emits the full L3 document — taxonomy, temporal bounds, segmentation, and model plus pipeline provenance — as first-class mapped fields rather than a free-form metadata bag.
