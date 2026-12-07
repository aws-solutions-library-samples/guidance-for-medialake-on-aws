# Files

- [Agents API](api.md) - Every HTTP route of the agents service, with its inputs, response and a request example, generated from the route handlers.
- [Agent interrupts, actions and approvals](approvals.md) - How a run pauses for approval, input or authorization, how a person decides, and how interrupts and actions expire and end.
- [Agents architecture](architecture.md) - The components of the agents service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Agent cost facts and invocations](cost.md) - How model usage becomes priced cost facts, how facts age from the hot tier to the cold tier, and how cost reports and invocation lists are read.
- [Agent delegations](delegations.md) - How a running agent hands work to another agent as a child run, how the grant narrows, and how a child's pause reaches the person who can answer it.
- [Agents deployment](deployment.md) - How the agents service is deployed, with its configuration, the API Gateway resources and service routes, caller proof, Region handling, AgentCore permissions and Transaction Search.
- [Agents events](events.md) - The events the agents service publishes and consumes, how they are delivered, and which events have no emitter.
- [Agent gateway and MCP clients](gateway.md) - How the AgentCore Gateway interceptor authorizes every tool call, shapes tool results, serves the inline player, and how external MCP clients and the Claude plugin use the same tools.
- [Interface agent runtime](interface-agent.md) - How the deployable interface agent runs one Fabric run, streams it to the chat, loads skills and tools on demand, and keeps secrets out of its records.
- [MCP servers and tools](mcp-servers.md) - How MCP servers are registered, validated, approved, probed and retired, how their tools are scanned and classified, and how credentials are held.
- [Agents](overview.md) - The Agents service holds the registries and the run records of Media Lake's agents, and gates, bounds and records what an agent runtime does.
- [Agent policy, entitlements and effective tools](policy.md) - How the tenant agent policy, entitlement restrictions, assignments and a chat's tool selection decide which models and tools a run may use.
- [Agent registry, deployments and model profiles](registry.md) - How agents, immutable versions, deployments, runtime profiles and model profiles are stored and managed, and how the router picks a deployment.
- [Agent runs](runs.md) - How a run starts, what a runtime ingests while it executes, how the run ends, and the timers and limits that bound it.
- [Agent chat sessions](sessions.md) - How a chat session, its canonical message history, its model choice and its memory are stored and read.
- [Agent skills](skills.md) - How skills and their immutable versions are created, imported, exported, owned and made available to agents and to the interface agent.
- [Agent workers](workers.md) - What each agents worker does, what triggers it, and how events, queues, tiering and tenant erasure fit together.
