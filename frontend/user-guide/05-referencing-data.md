# Referencing data between nodes

**You want to:** make a node use a value that comes from somewhere else — a
previous node's output, a pipeline variable, a value you chose at import — and know
which syntax does which.

This is the one thing the canvas cannot show you. There are **three syntaxes**, and
they differ in *when* they are resolved.

| Syntax | Resolved | By whom | Example |
|---|---|---|---|
| `${name}` | **once, at import** | you, on the import page | `${wait_seconds}` |
| `{{ref:prompt.x}}` / `{{ref:schema.x}}` | **once, at import** | the import, from your catalog | `{{ref:prompt.dialogue.extraction}}` |
| `{{nodes.<alias>.output.<path>}}` and the other `{{…}}` namespaces | **every run** | the pipeline, from that run's data | `{{nodes.manual_trigger.output.asset_id}}` |

A useful test: *if this pipeline runs twice on two different assets, does the value
change?* If yes, it is a `{{…}}` runtime reference. If it is the same for every run
in your account, it was a `${…}` template variable or a `{{ref:…}}`.

## 1. Template variables — `${name}`

A template author leaves a hole for a value only you know: a wait time, a model id, a
pipeline id. When you import, you fill it, and the value is written into your copy of
the pipeline as a literal. After import there is no `${…}` left anywhere; open the
node and you will see the value itself.

You met one in chapter 2: `${wait_seconds}` on *Learn: First Pipeline*. Open that
pipeline's `delay` node now — the seconds field shows `2` (or what you typed), not a
placeholder.

Rules:

- A variable **with a default** is optional at import.
- A variable **without a default is required**: the import parks until you supply it. *Learn: Chain by Event* uses this for `source_pipeline_id`, because another pipeline's id is something only your account can know.

## 2. Resource references — `{{ref:prompt.name}}`, `{{ref:schema.name}}`

Templates that use a prompt or a schema do not embed it; they reference it by a
logical name, and the import binds the name to the matching resource in *your*
catalog: `{{ref:prompt.dialogue.extraction}}` becomes your prompt's id. The plan on
the import page lists these bindings and complains if one cannot be resolved.

You rarely write these yourself. You will see them in the plan, and you may see
them in a template's body if you inspect it.

## 3. Runtime references — `{{nodes.…}}`, `{{vars.…}}`, and friends

These are the ones you write on the canvas. Text parameters accept one instead of a
literal, and so do JSON parameters — either as the whole value or inside a string in
the JSON. They are resolved for each run, per node, just before the node executes.

You rarely need to type one. **Insert a reference**, beside a parameter's label,
lists the nodes upstream of this one and the fields each declares, and writes the
reference for you (chapter 4). Each field there also has a **copy** button, for
pasting the reference somewhere the picker is not — another node's field, a prompt,
a note.

**From a real run.** Open a step in an execution (or in the canvas's replay) and
its **Output** tab lists, under **Use in another node**, every field that output
can be referenced by, with the value that run produced and a copy button for the
exact reference. This covers nodes that have not declared their fields: the list
comes from the output itself. Lists are referenced whole; add an index to pick one item.

### `nodes` — another node's output, by alias

```
{{nodes.manual_trigger.output.asset_id}}
{{nodes.s3_copy.output.copied.components}}
{{nodes.transcribe.output.transcript}}
```

`manual_trigger`, `s3_copy`, `transcribe` are **aliases** — the names nodes are
referred to by (chapter 4). `output` is always literal. What follows is a path into that
node's output. To find the paths, **hover the output port**: its card lists the
fields you can reference, with a line on each. Where a node has not declared its
fields yet, its reference page describes the output under **Outputs**. A reference
names an alias literally, so a reference to an alias no node has resolves to nothing
at run time — prefer **Insert a reference** to typing one.

**Which nodes can you reference?** Any node *upstream* of this one — connected to it,
directly or through others. A reference to a node that runs later has nothing to
read. Hovering an edge shows the references that cross it; an edge that carries none
is only ordering.

### List items and defaults

```
{{nodes.detect.output.labels[0]}}
{{nodes.detect.output.labels[-1].name}}
{{nodes.probe.output.language ?? "en"}}
{{nodes.probe.output.fps ?? 25}}
```

`[n]` picks one item of a list, counting from 0; `[-1]` is the last. A dotted number
(`labels.0`) means the same. An index past the end resolves to nothing.

`?? <default>` is used when the value is missing: the field is absent, the index is
past the end, or the node is not upstream. The default is a JSON literal — `"text"`
in double quotes (no quotes or backslashes inside), a number, `true`, `false` or
`null` — and keeps its type when the reference is the whole value. Inside a longer
string a `null` default becomes empty text. Without a default, a missing value
fails the step before it runs, and the error lists every reference that did not
resolve.

### `prev` — retired

You may see `{{prev.output.…}}` in old material. It named "whichever node is connected
to my input", which became ambiguous as soon as a node had two inputs, so it is gone.
The pipeline refuses it when you save (`PIPE_024`), and the canvas points at the node
that uses it. Name the upstream node by its alias instead:
`{{prev.output.asset_id}}` becomes `{{nodes.<alias>.output.asset_id}}`.

### `subject` — the asset this run is about

```
{{subject.url}}
{{subject.uri}}
{{subject.assetId}}
```

The asset the run was started on, as the representation this node asked for. A node
that works on the run's asset declares which representations it takes — for example
*viewing proxy, then original* — and the platform resolves the first one the asset
has before the node starts. `url` is a signed URL for it, `uri` its `s3://` location;
`purpose` says which one matched, and `representationId`, `structure` and
`componentCount` describe it. A specific file of a multi-file representation is
`{{subject.component(role=audio.dialogue).url}}`.

Only nodes that declare an asset offer `subject`: **Insert a reference** lists it
first, as *This run's asset*, on exactly those nodes. Anywhere else nothing resolves
it. If the asset has none of the representations the node takes, the step fails
before it runs and says which were missing.

For a *different* asset — a watermark, a logo — name it by id:
`{{assets.<assetId>.resolve(accepts=proxy/viewing).url}}`.

### `vars` — pipeline variables

```
{{vars.max_words}}
```

Declared in the Variables panel (chapter 4). A variable's value is the **first of**:

1. a value given for this run (runtime override, e.g. from a trigger form);
2. a value set for this pipeline in its environment;
3. a value set for the environment across the workspace;
4. the default you declared.

Types are checked: a `number` variable given `"abc"` fails the run with `VAR_002`.

### `env`, `params`, `ctx`, `assets`

| Namespace | What it holds |
|---|---|
| `env` | facts about the environment the pipeline runs in |
| `params` | the current node's own parameters (so one setting can echo another) |
| `ctx` | facts about this execution: ids, timestamps, the subject asset |
| `assets` | asset lookups (limited; prefer node outputs) |

You will mostly use `nodes` and `vars`.

### `prompts` — retired

You may see `{{prompts.…}}` in old material. It is gone; the pipeline refuses it with
`VAR_006`. Prompts are referenced with a prompt-reference parameter (a picker) or, in
templates, with `{{ref:prompt.…}}`.

## Worked example

The learning pack shows each syntax in a pipeline you can import and run.

*Learn: First Pipeline* has one template variable:

| Node | Parameter | Value | Which syntax |
|---|---|---|---|
| Wait | seconds | `${wait_seconds}` | template variable — became a literal when you imported |

*Learn: Blocks* chains its nodes with runtime references by alias:

| Node | Parameter | Value | Which syntax |
|---|---|---|---|
| Start Transcription | Audio S3 URI | `{{nodes.presign.output.uri}}` | runtime, by alias: the URL Resolve Audio produced in this run |
| Start Transcription | Asset ID | `{{nodes.manual_trigger.output.asset_id}}` | runtime, by alias: the asset the run was started on |
| Read Transcript | Asset ID | `{{nodes.manual_trigger.output.asset_id}}` | the same reference, read by a later node |
| Write Transcript Segments | Asset ID | `{{nodes.manual_trigger.output.asset_id}}` | the same reference again |

Several nodes can read one node's output; each names it by alias, so moving a node
on the canvas never changes what a reference reads.

## When it goes wrong

Runtime reference errors stop the run at the node that holds the reference. The
execution's step detail shows the code:

| Code | Meaning | Usual fix |
|---|---|---|
| `VAR_001` | the path did not resolve — wrong alias, wrong output name, or a variable with no value at any layer | check the alias on the canvas and the output name in the node's reference page; give the variable a default |
| `VAR_002` | the value exists but has the wrong type | fix the variable's type or the value |
| `VAR_003` | `{{prev.…}}` reached a run (it is refused at save) | use `nodes.<alias>` instead |
| `VAR_004` | two references depend on each other | break the loop |
| `VAR_005` | an unknown namespace (a typo like `{{node.x}}` — `node`, not `nodes`) | one of `nodes`, `vars`, `env`, `params`, `ctx`, `assets` |
| `VAR_006` | `{{prompts.…}}` | use a prompt reference parameter |

A reference that *looks* right but resolves to nothing usually means the upstream
node's output shape changed in a newer version. Compare the two versions in the
reference page's history.

Next: [Triggers](06-triggers.md).
