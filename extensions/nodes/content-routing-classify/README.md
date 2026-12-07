# Content Routing Classify

Labels a video — content type, programme form, production stage — and the model's confidence
for each, through the Models Service. The wording and the answer's shape are a Prompt Service
prompt (`prompt` parameter: `content-routing-first-pass-prompt` or
`content-routing-second-tier-prompt`); the node only fills its slots and reads the contracted
answer. Two tiers: `first_pass` on the evidence node's 16 frames, routing to `escalate` when the
content-type or programme-form confidence is below `escalationThreshold`; `second_tier` on the
evidence node's 32 `sheet_frames` drawn as two contact sheets plus an audio transcript, always
final. The output `routing`
is the `analysis.content-routing` namespace value.
