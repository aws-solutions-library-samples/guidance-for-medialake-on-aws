# vLLM Serving

The serving image of the `vllm-async` profile: the
Hugging Face vLLM DLC, pinned by digest. At start it verifies the staged bundle against
`MEDIALAKE_BUNDLE_DIGEST`, refuses any file the manifest does not list and any Python file, then
starts vLLM's OpenAI server on `127.0.0.1:8081` from `/opt/ml/model`, offline and without
`--trust-remote-code`.

SageMaker calls the proxy on 8080:

- `GET /ping`: 200 once vLLM is healthy, 503 while it loads.
- `POST /invocations`: one chat request, `{"messages": [{"role", "content"}...], "max_tokens",
  "temperature", "top_p", "stop", "seed"}`. Other fields are refused with 400. The answer is
  vLLM's chat completion plus `medialake: {computeSeconds, bundleDigest}`; the job is priced on
  `computeSeconds` at the instance's hourly rate.

The `vllm-async` contract adapter (`backend/src/models/infra/profiles/vllm-async.ts`) writes and
reads exactly these shapes.
