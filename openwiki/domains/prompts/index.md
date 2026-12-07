# Files

- [Prompts API](api.md) - Every HTTP route of the Prompts service, with its inputs, response and a request example, generated from the route handlers.
- [Prompts architecture](architecture.md) - The components of the Prompts service, what triggers each worker, the stores it uses, how it is deployed, and code-derived structural facts.
- [Prompt authoring](authoring.md) - The content model of a prompt, the template language, the draft and its optimistic lock, validation, and derived capability requirements.
- [Prompt catalog](catalog.md) - How prompts are created, named, referenced, listed, renamed, archived, restored and duplicated, and how name history is recorded.
- [Prompt compile and binding validation](compile.md) - How a published prompt version or a draft is rendered into the provider-neutral intermediate representation, and how a consumer's slot names are checked against a prompt.
- [Prompts events](events.md) - The events the Prompts service publishes and consumes, how they are delivered, and which contracts describe them.
- [Prompt output contracts](output-contracts.md) - How a prompt declares the shape of the answer, including segment definitions, schema bindings, transcript timelines, schema resolution and the cost gate.
- [Prompts](overview.md) - The Prompts service stores versioned prompt templates, compiles a published version into a provider-neutral request, and records how each prompt is used.
- [Prompt usage and executions](usage.md) - How executions that other services report become raw records and daily rollups, and how the usage and execution routes read them.
- [Prompt versions and aliases](versions.md) - How a draft is published as an immutable version, how versions are deprecated, how aliases point at versions, and how a consumer learns that a newer version exists.
