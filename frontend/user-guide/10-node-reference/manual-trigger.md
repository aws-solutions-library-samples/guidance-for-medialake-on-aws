# Manual Trigger

`manual-trigger` · latest **1.0.0** · runs as `eventbridge`

> Starts the pipeline when a user runs it from the Asset Bin, on the selected assets, segments or entities, with the parameters the trigger form asks for.

Starts the pipeline when a user runs it from the Asset Bin on the assets, segments or
entities they selected. One run per subject; the Bin groups them as a run group.

Declare on the canvas what the pipeline runs on (`accepts` asset types, `subjectKinds`) and
what it asks the user (`trigger_form[]`). The Bin renders the form — text, select,
multi-select, number, switch, JSON — validates required fields and option membership, and
the values reach nodes as `{{nodes.<alias>.output.params.<name>}}`. A `multiselect` field is
a list, which is how a pipeline lets the user pick several aspect ratios in one run; a
node reads it with `{{nodes.manual_trigger.output.params.aspect_ratios ?? ["9x16"]}}`.

A segment subject (a time range of a video, say) is passed whole to the run; nodes that
honour it (`mediaconvert-submit` with `clip_to_subject_segment`) act on the segment only.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when the pipeline is manually triggered |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `accepts` | Asset Types | `multiselect` | config | `[]` |  | Asset types this pipeline runs on. Leave empty for any type. The Bin offers the pipeline only for compatible selections. |
| `subjectKinds` | Subject Kinds | `multiselect` | config | `[]` |  | What a run acts on: whole assets (default), asset segments (a time range, region or page range of an asset, each run clipped to it), or entities. Leave empty for whole assets only. |
| `trigger_form` | Trigger Form | `group` | config | `[]` |  | Parameters the user fills in when running the pipeline from the Bin. Each field's value reaches nodes as {{nodes.<trigger alias>.output.params.<name>}}; a multiselect delivers a list. Defaults are applied when the user leaves a field empty. |
| &nbsp;&nbsp;`name` | Field Name | `text` | config | `` |  | The parameter name nodes read (letters, digits, underscore). |
| &nbsp;&nbsp;`type` | Field Type | `select` | config | `text` |  | The control the Bin renders. |
| &nbsp;&nbsp;`label` | Label | `text` | config | `` |  | What the user sees above the control. |
| &nbsp;&nbsp;`description` | Help Text | `text` | config | `` |  | Shown under the control. |
| &nbsp;&nbsp;`required` | Required | `boolean` | config | `false` |  | The run cannot start without a value. |
| &nbsp;&nbsp;`default` | Default Value | `json` | config |  |  | Used when the user leaves the field empty. A string for text/select, a list for multiselect, a number, true/false, or any JSON for a json field. |
| &nbsp;&nbsp;`options` | Options | `group` | config | `[]` |  | For select and multiselect: the values the user may pick. |
| &nbsp;&nbsp;&nbsp;&nbsp;`value` | Value | `text` | config | `` |  | The stored value. |
| &nbsp;&nbsp;&nbsp;&nbsp;`label` | Label | `text` | config | `` |  | What the user sees. |
| `payload` | Default Payload | `json` | config | `{}` |  | Optional default JSON payload merged into every run's parameters. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Starts the pipeline when a user runs it from the Asset Bin, on the selected |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
