"""Agents Service versioned contracts.

Shared schema definitions for cross-unit data seams:
- SSE event stream contract
- Tool catalog entry schema
- Context payload schema

These are CI-conformance-tested per consumer.

The compiled-revision-artifact, session-registration, completion-callback and
task-invocation modules were removed in the Agent Fabric refactor: they described old seams that no code imports. The agents
event and shared-schema contracts now live under contracts/events/,
contracts/agent-fabric/, contracts/agent-runtime/, contracts/agent-message-parts/,
contracts/agent-gateway/, contracts/teams/ and contracts/auth/.
"""

__version__ = "1.0.0"
