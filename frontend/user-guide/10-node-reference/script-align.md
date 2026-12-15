# Align Script to Cut

`script-align` · latest **1.0.0** · runs as `lambda`

> Places a screenplay's scenes on a cut from their dialogue — and, with a picture pass, the scenes dialogue cannot — snaps to shot cuts, and stages structure.scenes rows naming each narrative scene.

Places a screenplay's scenes on a cut's timeline from what is said in them, and stages the
`structure.scenes` lane rows for Update Asset Metadata.

- **Anchors, not a global alignment.** A run of words that occurs exactly once in the cut's
  `audio.transcript` lane and exactly once in the whole script pins one scene to one moment
  — whatever order the editor put the scenes in.
- A scene's anchors are grouped in time and the densest group wins, so one stray match
  elsewhere cannot stretch it; it spans the transcript rows of its first and last anchor.
- Boundaries snap to the nearest `video.shots` cut within **Snap Tolerance**; overlaps are
  split where the scenes meet.
- Each row carries the scene number, INT/EXT, time of day and `narrativeSceneRef` — the
  narrative scene entity [Parse Screenplay](../screenplay-parse/README.md) wrote.

A scene with too little distinctive dialogue (silent scenes, montages, stock exchanges) is
reported under `report.unplaced` with its reason, never placed by guesswork. The lane — a
version replaces the whole lane — is the positioned record, so re-aligning after a re-cut
leaves nothing stale.

Wire it after Parse Screenplay; the cut is the run's subject (or **Cut Asset ID**), never
the upstream payload's asset id, which is the script.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `screenplay` *(required)* |  | Parse Screenplay's output — its screenplay.uri is the staged dialogue this step aligns. |
| `vision` |  | Analyze Video's collected output for the screenplay-scene-segments prompt. Wire it so this step runs after the picture pass; the segments themselves are read from vision_segments. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `scenes` |  | output.scenes is the {uri, total_items, sha256} artifact reference to the structure.scenes rows, for Update Asset Metadata's itemsSourceUri. output.report lists where each scene landed, how (dialogue or vision), and why any did not. |
| `failure` |  | No screenplay, no transcript, or the alignment could not be staged. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `asset_id` | Cut Asset ID | `text` | config | `` |  | The video to place the scenes on. Defaults to the run's single subject — never to the upstream payload's asset id, which is the script. |
| `screenplay_uri` | Screenplay URI | `text` | config | `` |  | Optional explicit s3:// URI of a staged screenplay. Leave blank to read the wired Parse Screenplay output (output.screenplay.uri). |
| `transcript_namespace` | Transcript Lane | `text` | config | `audio.transcript` |  | The lane of timed speech to align against. |
| `shots_namespace` | Shots Lane | `text` | config | `video.shots` |  | The lane whose shot starts the scene boundaries snap to. Clear it to place boundaries on speech alone. |
| `vision_segments` | Picture Pass Segments | `array` | wired |  |  | Analyze Video's collected segments for the screenplay-scene-segments prompt, as a whole-value reference such as {{nodes.analyze_collect.output.segments}}. When set, scenes the dialogue cannot place are placed from the picture inside the gaps their placed neighbours bound, as placementMethod vision with a confidence of at most 0.5. Leave blank for dialogue only. An unresolved reference is refused, never read as 'the picture placed nothing'. |
| `snap_tolerance_ms` | Snap Tolerance (ms) | `number (integer)` | config | `1500` |  | How far a boundary may move to land on a cut. |
| `ngram` | Anchor Length (words) | `number (integer)` | config | `4` |  | Words in a distinctive phrase. Longer is stricter; shorter places more scenes with weaker evidence. A three-word pass always follows for scenes the first could not place. |
| `min_anchors` | Minimum Anchors | `number (integer)` | config | `2` |  | Distinctive phrases a scene needs, in one stretch of the cut, to be placed. |
| `max_gap_ms` | Maximum Gap (ms) | `number (integer)` | config | `120000` |  | Anchors further apart than this are treated as different places in the cut; the scene takes the densest one. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-10-13 | feature | First release. Places a screenplay's scenes on a cut's timeline by matching each |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
