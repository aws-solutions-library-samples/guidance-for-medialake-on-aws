# Align Screenplay to Cut with Vision

[Align Screenplay to Cut](../script-alignment-pipeline/README.md) plus a picture pass, for
cuts whose scenes are not all dialogue. Run it on a cut — a video with an
`audio.transcript` lane, ideally a `video.shots` lane too — with the screenplay's asset id
in the run form:

1. **Parse Screenplay** writes the script's narrative graph and stages its dialogue;
2. **Analyze Video** asks TwelveLabs Pegasus for the cut's scenes as the picture shows them
   (the `screenplay-scene-segments` prompt: setting, interior or exterior, light);
3. **Align Script to Cut** places each scene where its dialogue is spoken, then places the
   scenes it could not — an establishing shot, a chase, a montage — from the picture,
   inside the gap between the scenes either side of them, by agreement with their
   headings; every span snaps to the nearest shot cut;
4. **Update Asset Metadata** publishes the `structure.scenes` lane.

A span placed from the picture says so (`placementMethod: vision`) and never claims a
confidence above 0.5. Each run is one billed pass over the cut. Pegasus runs on Amazon
Bedrock by default (`pegasus_model`: `bedrock/twelvelabs.pegasus-1-5-v1:0`), which needs no
API key; on Bedrock the cut's viewing proxy must be under 2 GiB and two hours. Set
`pegasus_model` to `twelvelabs/pegasus1.5` to use the TwelveLabs platform, which needs
TwelveLabs set up as a model provider. Ships in the OMC Narrative Package.
