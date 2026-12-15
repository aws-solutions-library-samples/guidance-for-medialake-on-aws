# Align Script to Cut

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
