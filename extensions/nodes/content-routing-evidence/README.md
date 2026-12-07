# Content Routing Evidence

Chooses the frames a video is routed on: one per 16 normalised positions (2 %–97 %), the best
within ±3 s of the 1 fps filmstrip by black, flat, blur and near-duplicate gates. Every rejected
candidate is recorded in the evidence manifest (`evidence_uri`). Also emits the technical facts
line every classifier prompt carries and the three audio windows (15/50/85 %) the second tier
transcribes. It also selects the second tier's 32 contact-sheet frames (±2 s,
same gates) as `sheet_frames`, and the selection code lives in the node itself. A
static or near-static video (a slate, a held graphic, a locked-off shot) is routed on the few
frames that differ instead of failing; the node fails, without retries, only when no frame passes
the gates.
