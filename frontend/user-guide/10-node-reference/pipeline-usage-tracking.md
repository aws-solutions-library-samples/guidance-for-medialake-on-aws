# Pipeline Usage Tracking

`pipeline-usage-tracking` · latest **1.0.0** · runs as `lambda`

> Prices the current pipeline execution per Step Functions state.

Prices the current pipeline execution per Step Functions state. Reads the run's own execution history, resolves each invoked Lambda's memory and architecture, and writes a usage_tracking.json with invocation counts, billed seconds and estimated cost, plus the run's wall time and total. The equivalent of Media2Cloud V6's StateUsageTracking, and the aggregate the platform's per-node CloudWatch metrics cannot give on their own. Never fails the pipeline: if the history or a function configuration cannot be read it reports status 'unavailable' with a reason and still succeeds, because cost accounting describes work that has already been billed.

### Inputs

- `input` — any. Position only — this node reads the EXECUTION, not its input. Wire it last so the history it prices includes every state before it.

### Outputs

- `usage` — any. The run's cost summary inline (total, wall time, state and invocation counts) plus usage_uri pointing at the full per-state document.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Position only — this node reads the EXECUTION, not its input. Wire it last so the history it prices includes every state before it. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `usage` |  | The run's cost summary inline (total, wall time, state and invocation counts) plus usage_uri pointing at the full per-state document. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Prices the current pipeline execution per Step Functions state. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
