# Echo (Rust, full middleware)

Reference Rust node using the FULL middleware decorator: reads input.json from the execution prefix, emits NodeRunStarted, runs the handler, writes output.json (node-IO envelope) + metadata.json, emits NodeRunCompleted to EventBridge, and returns {payload_uri, status, correlation_id} to Step Functions. On failure it writes error.json and surfaces the taxonomy errorType (NodeContractError, ...) so SFN Retry/Catch matches. Built x86_64 (native on the zip build host).
