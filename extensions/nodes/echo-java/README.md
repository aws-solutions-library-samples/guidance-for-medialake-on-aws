# Echo (Java)

Reference Java pipeline node on the java21 managed Lambda runtime. Extends the Java node-middleware NodeHandler: reads input.json, emits NodeRunStarted, runs the handler, writes output.json (node-IO envelope) + metadata.json, emits NodeRunCompleted, and returns {payload_uri, status, correlation_id}. On failure it writes error.json and surfaces the taxonomy errorType so Step Functions Retry/Catch matches. Canonical-JSON digests are byte-identical to the Python/JS/Rust middleware.
