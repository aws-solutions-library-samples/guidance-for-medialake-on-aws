"""Contract test harness for the Agents Service S2S Task Invocation surface.

These tests exercise the task surface end-to-end against a deployed environment:
- Submit tasks (including verdict-producing review tasks)
- Observe progress events
- Verify completion delivery (EventBridge)
- Test tool-policy enforcement (out-of-policy attempts)
- Test timeout and cancellation
- Golden contract fixtures for the pipelines dispatcher

Run with: pytest tests/agents/contract/ -v --env=dev
"""
