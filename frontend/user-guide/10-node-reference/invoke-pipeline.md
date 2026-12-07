# Invoke Pipeline

`invoke-pipeline` · latest **1.0.0** · runs as `task_token`

> Invokes another managed pipeline as a child execution with lineage: one child and wait for it, one per item and continue, or one per item and wait for all. Failures propagate, aborts cascade.

Invoke another managed pipeline as a child execution with full lineage propagation. Child carries SPAWNED lineage, failures propagate, aborts cascade.

### Children

- **One child, wait for it** (`single`, default). The wait is
  registered before the child is started, so a fast child cannot finish first.
- **One per item, don't wait** (`start_each`): one child per item of **Items** or
  **Items URI**; the step compiles to a plain Lambda Task (no task token) and continues
  as soon as every start is enqueued. The children's completions are not bridged back.
- **One per item, wait for all** (`wait_all`): one task token, one pending job per child
  and a `GROUP#` record (`register_async_job_group`). The completion router counts each
  child once and resumes the step once: success with every child listed, or failure at
  the first failed child (`failure_policy: fail_fast`; `wait_for_all` lists failures).
- Up to **Max Items** (default 100, at most 500). Each child's input is the Input Mapping
  over the step's input plus the item under **Item Field**; an item's `assetId` becomes
  the child's subject.
- Child execution names are derived from (execution, node, map item, redrive, retry,
  item index), so a duplicate invocation of the same attempt never starts a second child.
- `map_compatible: true`, `write_scope: item_isolated`: Invoke Pipeline can be the step
  of a Map Items node, where each item gets its own `single` child and its own wait.
  The collection modes are refused inside a Map.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Trigger |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | One child: the child's declared outputs when it finished. Several: children (index, child_execution_id, and for wait_all each child's status and output_uri or error), count, succeeded, failed. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `target_pipeline_id` | Target Pipeline | `text` | wired |  |  | The pipeline to invoke as a child execution |
| `targetPipelineName` | Child pipeline name | `text` | config |  |  | The child pipeline's display name. Its trigger queue is named after it, and this node may not enumerate queues to discover it — so a child is addressed by id AND name. |
| `target_environment` | Environment | `select` | wired | `production` |  | Which environment/alias to run |
| `input_mapping` | Input Mapping | `json` | wired |  |  | Map child input fields to parent data paths |
| `collection_mode` | Children | `select` | config | `single` |  | One child (the step waits for it); one child per item, continuing at once; or one child per item, waiting for all of them. |
| `items` | Items | `text` | config | `` |  | The list to start one child per item for, as a reference such as {{nodes.<step>.output.items}}. Empty reads 'items' from the step's input. |
| `itemsUri` | Items URI | `text` | config | `` |  | An S3 URI of a list this run wrote, such as {{nodes.<step>.output.items_uri}}. Takes precedence over Items. |
| `item_input_key` | Item Field | `text` | config | `item` |  | The field of each child's input that holds its item. An item with an assetId also makes that asset the child's subject. |
| `max_items` | Max Items | `number (integer)` | config | `100` |  | Refuse a list longer than this (1 to 500). Use a map-items node for more. |
| `failure_policy` | If a Child Fails | `select` | config | `fail_fast` |  | Fail the step at the first failed child, or wait for every child and list the failures in the output. |
| `propagate_abort` | Cascade Abort | `boolean` | wired | `true` |  | Abort child execution when parent is aborted |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `900` |  | How long the step waits for its child (or, waiting for all, for every child) before it fails. 60 to 604800 (seven days). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Invokes another managed pipeline as a child execution with lineage: one child |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
