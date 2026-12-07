# Text Embeddings Inference CPU Serving

The serving image of the `tei-async` profile: AWS's
TEI CPU DLC, pinned by digest, with an entrypoint that verifies the staged bundle against
`MEDIALAKE_BUNDLE_DIGEST` and then runs `text-embeddings-router` on `/opt/ml/model` with the Hub
offline.

SageMaker async calls `/invocations` with TEI's own body, `{"inputs": "<text>"}` or
`{"inputs": ["<text>", …]}`, and writes the response (one float array per input) to the output
path. The `tei-async` contract adapter (`backend/src/models/infra/profiles/tei-async.ts`) writes
and reads exactly those shapes.

TEI listens on `127.0.0.1:8081` behind a small Python proxy on 8080. The proxy
forwards `/invocations` to TEI's `/embed` unchanged and answers
`{"embeddings": [...], "medialake": {"computeSeconds": <float>}}`: the engine's time for the
request, which the job is priced on at the instance's hourly rate. `/ping` is TEI's `/health`.
