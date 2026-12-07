# Face Appearances — Video

Finds the people in a video and puts them on its timeline: frames are sampled, faces detected in packed grids, tracked within shots, clustered into one entry per person, named where a celebrity vote decides, and published as the 'appearances.people' segment lane. Reads no face collection, stores no face vector and creates no identities — every appearance carries a run-scoped cluster id, never a person id.
