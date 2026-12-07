# Files

- [Pipelines API](api.md) - Every HTTP route of the Pipelines service, with its inputs, response and a request example, generated from the route handlers.
- [Pipelines architecture](architecture.md) - The components of the Pipelines service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Asynchronous node jobs](async-jobs.md) - How a node waits for an external job, how the completion router correlates an event with the paused step, and how the sweeper fails or keeps alive pending jobs.
- [Pipeline authoring](authoring.md) - How a pipeline is created, edited, versioned, promoted, renamed, cloned, paused and deleted, and how access to one pipeline is decided.
- [Pipelines data model](data-model.md) - The tables, key layouts and record families of the Pipelines service, and the indices and cold tier that project them.
- [Pipeline deployment](deployment.md) - How the deploy worker turns a definition into a state machine, node functions, roles, trigger rules and queues, and how it undeploys, tests and adopts node patches.
- [Pipelines events](events.md) - The events the Pipelines service publishes and consumes, how each is delivered, and a generated example.
- [Pipeline executions](executions.md) - How executions and steps are recorded, projected, archived and read, and how Resume, Re-run, batch retry and abort act on them.
- [Node behaviours that shape pipelines](node-behaviours.md) - The node runtimes the service provisions, and how the streaming transcode, wait-for-ingest, partial media info, social reframing and diarization nodes behave inside a pipeline.
- [Pipelines](overview.md) - The Pipelines service stores pipeline definitions, deploys each one as a Step Functions state machine, starts and records executions, and groups manual launches into run groups that settle once.
- [Execution playback](playback.md) - The journal-first record of canonical execution events, the current-state document, the coverage check, the two read routes and the recovery tools.
- [Run groups and batch settlement](run-groups.md) - How one manual launch on many subjects becomes a run group, the order of the creation checks, how the group settles into BatchSettled once, and how a batch-settled trigger reacts.
- [Step failures, the step DLQ and auto-redrive](step-failures.md) - How the compiled state machine retries and catches failures by error class, how a failed step becomes a dead-letter record, and how the redrive worker resumes or escalates it.
- [Pipeline triggers and execution starts](triggers.md) - How events, manual requests, Re-runs and run groups become executions, how compound triggers decide a start, and how the trigger worker limits concurrency and chains.
- [Pipeline validation](validation.md) - The checks that run on a pipeline definition at save, at validate and at deploy, and the error codes they return.
