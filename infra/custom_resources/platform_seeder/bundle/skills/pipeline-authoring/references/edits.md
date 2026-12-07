# canvas_apply_edits

```json
{
  "edits": [
    { "op": "add_node", "ref": "t", "nodeId": "upload-trigger" },
    { "op": "add_node", "ref": "a", "nodeId": "analyze-image", "settings": { "maxTokens": 1024 } },
    { "op": "connect", "from": "t", "to": "a" },
    { "op": "set_name", "name": "Image descriptions" }
  ]
}
```

Name a node by its `id` from `canvas_get_pipeline`, by the `ref` you gave it in an `add_node` earlier in the same call, or by its exact label (case does not matter; a label two nodes share is refused).

| op | fields | what it does |
|---|---|---|
| `add_node` | `nodeId` (catalog id), optional `ref`, `label`, `settings`, `position` | Adds a node. Without a position it is placed after the node feeding it. |
| `update_node` | `node`, and `settings` and/or `label` | Merges `settings` into the node's settings; a `null` value removes that setting. |
| `remove_node` | `node` | Removes the node and its connections. |
| `connect` | `from`, `to`, optional `fromHandle`, `toHandle` | Connects an output port to an input port, with the same rules as dragging a connection. |
| `disconnect` | `edge`, or `from` and `to` | Removes a connection. |
| `set_name` | `name` | Names the pipeline. |

The answer:

- `results[]`: one per edit, in order, with `ok`, the `id` it created or changed, or an `error` saying what to fix.
- `refs`: the id each `ref` was given, for later calls.
- `validation`: `valid`, `errors[]` and `warnings[]`. Each issue has a `code`, a `message` and, when it is about one node, that node's `id`. `serverChecked: false` means only the canvas's own checks ran, so the answer is partial.
- `canvas`: the pipeline after the edits.

Common error codes: `DISCONNECTED` (a node with no connections), `PIPE_035` (a setting the node refuses: missing, not an allowed option, out of range), `PIPE_009` (a required input not connected), `PIPE_007` (ports that carry different kinds of data), `PIPE_006` (a cycle), `PIPE_001` (a trigger with an input), `PIPE_014` (a node type the catalog does not have).
