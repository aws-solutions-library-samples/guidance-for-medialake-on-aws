# Align Screenplay to Cut

Run on a cut — a video with an `audio.transcript` lane, ideally a `video.shots` lane too —
with the screenplay's asset id in the run form:

1. **Parse Screenplay** writes the script's narrative graph and stages its dialogue;
2. **Align Script to Cut** places each scene where its dialogue is spoken, snapped to the
   nearest shot cut;
3. **Update Asset Metadata** publishes the `structure.scenes` lane, each span naming the
   narrative scene it is.

Scenes without enough distinctive dialogue are reported, not placed; to place them from the
picture, run [Align Screenplay to Cut with Vision](../script-alignment-vision-pipeline/README.md)
on the same cut. Every span says how it was placed (`placementMethod`). Ships in the OMC
Narrative Package, which installs the scene types and the `structure.scenes` schema this pipeline writes.
