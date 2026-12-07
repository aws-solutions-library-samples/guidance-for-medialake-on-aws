# Music Detection

Where music plays — one span per detected stretch of music, on the asset's timeline, with the model's confidence. The lane the Music Compliance Pipeline's detection step writes (`audio.music-detection`). Import this before importing that pipeline.

The lane is held out of the search index (it nominates no `textFields`): a detection span says only that music is present, which is a facet rather than text to match. Spans are not coalesced — each detected stretch is its own retrieval unit.
