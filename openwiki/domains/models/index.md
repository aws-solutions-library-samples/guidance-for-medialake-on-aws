# Files

- [Models API](api.md) - Every HTTP route of the Models service, with its inputs and response, generated from the route table and the route handlers.
- [Models architecture](architecture.md) - The components of the Models service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Models async jobs](async-jobs.md) - The queue, workers, leases, poll generations, deadlines, sweeper, dead-letter consumer and provider-task runner that execute long model invocations.
- [Models AudioShake provider](audioshake.md) - How the Models service calls AudioShake for stem separation, diarization, music detection and identification, and lyric transcription and alignment, and how the audio analysis pipeline nodes use it.
- [Models catalog](catalog.md) - Providers, provider models, aliases, catalog synchronization, derived capabilities, access states and the model search index.
- [Models data model](data-model.md) - The tables of the Models service, their keys, records, retention and the sweep index, plus the runtime control-plane table.
- [Models events](events.md) - The events that the Models service publishes and consumes, how they are delivered and which domains subscribe to them.
- [Models invocation history](invocation-history.md) - The three tiers that hold invocation records, the stream consumers that feed them, the read route that ladders across them, and cold-tier retention.
- [Models invocation](invocation.md) - The invocation routes of the Models service, the shared invocation pipeline, request validation, idempotency, structured output checking and saving generated media.
- [Models](overview.md) - The Models service catalogs AI providers and models, invokes them for every other service, runs long invocations as queued jobs, records usage and cost, and manages self-hosted runtime models.
- [Models policy and routing](policy-and-routing.md) - How the Models service resolves a model reference, evaluates the tenant policy, orders alias routes, picks a Bedrock inference profile and keeps a pinned Region in the deployment's geography.
- [Models pricing and cost](pricing-and-cost.md) - How the Models service measures usage, prices it with rate cards, resolves AWS Price List rates, aggregates cost and serves rates to other domains.
- [Models providers](providers.md) - The provider adapters of the Models service, the TwelveLabs, Bedrock Pegasus, Meta, ElevenLabs, fal and Higgsfield integrations, and the safe fetch rules for untrusted URLs.
- [Models runtime control plane](runtime-models.md) - How self-hosted runtime models are installed, upgraded and removed, the sources, drivers and serving profiles they use, the Hugging Face import flow and the API routes of the control plane.
- [Models runtime operations](runtime-operations.md) - Locations, placement policies, previews and rollouts, the workers and state machines of the runtime control plane, reconciliation, status delivery and alarms.
