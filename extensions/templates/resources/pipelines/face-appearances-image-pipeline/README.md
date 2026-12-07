# Face Appearances — Image

Finds the people in a still image and records them as the 'appearances.people' lane: the picture is decoded to a readable proxy, faces detected, clustered into one entry per person and named where a celebrity vote decides. Reads no face collection, stores no face vector and creates no identities — every appearance carries a run-scoped cluster id, never a person id.
