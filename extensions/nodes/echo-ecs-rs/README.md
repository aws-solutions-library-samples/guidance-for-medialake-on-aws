# Echo on Fargate (Rust)

Reference Rust ECS Fargate node. Runs as a Fargate task whose container ENTRYPOINT is the shared Rust node-middleware ECS adapter — it loads the dispatch event, pumps the task-token heartbeat, runs the handler, and redeems the token via SendTaskSuccess/SendTaskFailure. Demonstrates the long-running (hours, not 15 minutes) container tier for Rust.
