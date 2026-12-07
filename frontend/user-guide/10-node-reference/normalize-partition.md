# Normalize Partition

`normalize-partition` · latest **1.0.0** · runs as `lambda`

> Turns a claimed partition into an actual one, deterministically.

Turns a claimed partition into an actual one, deterministically. Snaps every boundary to a real cue value, orders the items, closes every hole by INSERTING an untyped item (never by extending a neighbour, which would attribute one item's content to another), trims overlaps, and reports each hole with its cue range so a repair pass can target exactly those. Measured need: a model asked to partition a transcript returned boundaries no cue carries (4 of 13 and 1 of 17 on two real programmes) and left a 34-cue hole that swallowed a named person's clip together with the presenter introducing him — with valid JSON and no signal. This node asserts nothing about meaning: it never merges, re-labels or decides two items are one, because every one of those is a judgement. It enforces only arithmetic the caller can check. Also compares the voices heard inside each item against the participants it declares, and reports any that speak but are not listed — on real material a recorded excerpt played into a studio two-way, which is how a named guest's whole clip stayed invisible. It reports, never resolves: where a clip begins and whether it deserves its own item is a judgement, and splitting on this signal would break the partition just guaranteed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | Upstream output holding the claimed partition (resolved via sourcePath + listPath). A verbatim JSON string is parsed automatically. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `normalized` |  | {items, gaps[{start_cue, end_cue, cue_count, start_time, end_time}], items_in, items_out, boundaries_snapped, overlaps_trimmed, gaps_filled, gap_cue_count, absorbed_speakers[{item_index, speaker_id, cue_count, start_cue, end_cue, declared_speakers}], absorbed_count, cue_count, coverage}. The list is also emitted under its original key so a downstream step wired to that path keeps working. With `segmentItems` configured it also carries `segment_items` (write-ready {timeRange, payload} rows for a timeline lane, built from the SNAPPED boundaries so a lane marker and the entity minted on the same start cannot disagree) and `segment_item_count`. |
| `failure` |  | Structured NodeError when the cue list or the item list cannot be resolved, or when a cue reference is still unresolved. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `cues` | Cue List | `text` | config | `` |  | Reference to the cue list the boundaries are snapped against, e.g. {{nodes.load_output.output.transcript}}. Accepts a JSON string. Use this when the cue list belongs to a node that is not this node's immediate upstream — nothing validates alias references at deploy time, so an unresolved reference fails loudly here rather than silently snapping against nothing. |
| `cuesSourcePath` | Cue List Path | `text` | config | `` |  | Alternative to 'cues': a dot path into this node's own input holding the cue list. |
| `sourcePath` | Source Path | `text` | config | `analysis` |  | Dot-path to the object holding the item list (e.g. 'analysis'). Empty means the whole payload. |
| `listPath` | List Path | `text` | config | `segments` |  | Dot-path, relative to the source, resolving to the item array (e.g. 'segments'). |
| `allowEmpty` | Allow Empty List | `boolean` | config | `false` |  | When on, a list that is empty or absent (the model found nothing of this kind, for example no songs in a cooking demo) is an empty partition: items and segment_items come back as [] and the run continues. Pair the writing step with skipIfEmpty. Off (default), an empty or absent list fails the step, as before. A value that is present but not a list always fails. |
| `allowNoCues` | Allow No Cues | `boolean` | config | `false` |  | When on, an EMPTY cue list (a clip with no speech, so the transcript has no cues) passes the items through as claimed: ordered by start, with no snapping, gap filling or overlap trimming, and cue_count 0. Off (default), an empty cue list fails the step. A cue list whose rows cannot be read always fails. |
| `startField` | Start Field | `text` | config | `start_time` |  | Field on each item holding its start boundary. |
| `endField` | End Field | `text` | config | `end_time` |  | Field on each item holding its end boundary. |
| `cueStartField` | Cue Start Field | `text` | config | `` |  | Field on each CUE holding its start. Defaults to startField. |
| `cueEndField` | Cue End Field | `text` | config | `` |  | Field on each CUE holding its end. Defaults to endField. |
| `fillWith` | Filler Template | `json` | config | `{}` |  | Fields applied to every inserted item, e.g. {"kind": "untyped", "participants": [], "topics": [], "locations": []}. Give it whatever shape the downstream step requires, so a filler is a well-formed item rather than a special case nothing can read. |
| `speakerField` | Cue Speaker Field | `text` | config | `speaker_id` |  | Field on each CUE holding the voice label. Used only to compare against the participants an item declares. |
| `participantsPath` | Participants Path | `text` | config | `participants` |  | Path within each item to its declared participants. An item declaring none is never flagged: it is not a conversation, and flagging every monologue would bury the real finding. |
| `participantSpeakerField` | Participant Speaker Field | `text` | config | `` |  | Field on each declared participant holding its voice label. Defaults to speakerField. |
| `segmentItems` | Segment Items | `json` | wired |  |  | When present, also emit write-ready timeline rows under `segment_items` ({timeRange:{start_time,duration} as OTIO RationalTime pairs in SECONDS, payload}). Absent, nothing is emitted. Pair the consuming update-asset-metadata step with skipIfEmpty: a partition with no matching item is a legitimate outcome, not a failure. Keys: onlyWhen {path, equals[]}; labelPath (dot path copied to payload.label); payloadPaths {laneField: dotPath}; payloadPath (a dot path to an OBJECT copied whole into the payload, e.g. 'metadata' for a segment answer whose keys are the lane's field names); skipInserted (leave out the fillers this node inserted — for a sparse timeline). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Turns a claimed partition into an actual one, deterministically. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
