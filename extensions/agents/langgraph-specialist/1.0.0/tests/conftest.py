"""Test harness for the LangGraph specialist container.

Puts the container's ``src/`` on ``sys.path``. Unlike the interface agent, nothing is
stubbed: the suite runs against the real ``langgraph`` from ``requirements.txt``
(``make test-agent-runtime``), and skips the graph tests where it is absent.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import jsonschema
from referencing import Registry
from referencing.jsonschema import DRAFT202012

_VERSION_ROOT = os.path.dirname(os.path.dirname(__file__))
_SRC = os.path.join(_VERSION_ROOT, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

CONTRACTS = Path(__file__).resolve().parents[5] / "contracts"


def _registry() -> Registry:
    resources = []
    for path in CONTRACTS.rglob("*.schema.json"):
        if "node_modules" in path.parts:
            continue
        doc = json.loads(path.read_text())
        resources.append((doc["$id"], DRAFT202012.create_resource(doc)))
    return Registry().with_resources(resources)


BATCH = jsonschema.Draft202012Validator(
    {"$ref": "https://example.com/contracts/agent-runtime/ingest-batch.schema.json"},
    registry=_registry(),
)

CONTEXT = {
    "runId": "run-1",
    "kind": "child",
    "tenantId": "default",
    "sessionId": None,
    "actor": {"type": "agent", "id": "parent", "onBehalfOf": {"type": "user", "id": "u-1"}},
    "agentVersion": {
        "agentId": "lg-1",
        "version": "1.0.0",
        "digest": "sha256:x",
        "instructions": "Summarise the task in one sentence.",
        "skills": [],
    },
    "model": {
        "modelProfileId": "mp-1",
        "providerModelId": "anthropic.claude",
        "fallbackProviderModelIds": ["anthropic.claude-fallback"],
    },
    "tools": {"gatewayUrl": "https://gw", "allowedGatewayToolNames": []},
    "history": {
        "fromSequence": 0,
        "messages": [
            {
                "role": "user",
                "parts": [
                    {
                        "id": "u1",
                        "type": "text",
                        "version": "1.0.0",
                        "payload": {"text": "Summarise: three clips of a match."},
                    }
                ],
            }
        ],
    },
    "limits": {"deadline": "2099-01-01T00:00:00Z", "maxInvocations": 10},
    "ingest": {"nextBatchSequence": 2, "nextEventSequence": 7},
}


class FakeTransport:
    """Answers the context, then accepts every batch unless told otherwise."""

    def __init__(self, answers=None, *, context=None):
        self.calls: list[tuple[str, dict, dict]] = []
        self._answers = list(answers or [])
        self._context = context or CONTEXT

    def post(self, path, body, headers):
        self.calls.append((path, json.loads(json.dumps(body)), dict(headers)))
        if self._answers:
            answer = self._answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if path.endswith("/context"):
            return 200, {"data": self._context}
        last = body["events"][-1]["sequence"] if body.get("events") else -1
        return 202, {"data": {"acceptedThroughSequence": last, "runStatus": "running"}}

    def batches(self):
        return [(b, h) for p, b, h in self.calls if p.endswith("/events")]

    def events(self):
        return [e for b, _ in self.batches() for e in b.get("events") or []]
