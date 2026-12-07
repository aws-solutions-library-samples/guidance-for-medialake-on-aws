# Delay

Deterministic pause compiled to a native Step Functions Wait state (1-900 seconds). No Lambda runs during the wait — the state machine itself idles, making playback scrubbing and time-compression testable with known gaps.

## Waiting until a time from another step

Set **Until** to one reference, `{{nodes.<step>.output.<path>}}`, whose value is an RFC 3339
timestamp (`2027-01-15T09:00:00Z`). The step must run before the Delay, or be the trigger
(`{{nodes.<trigger>.output.params.publish_at}}`). Indexes count from 0 (`slots[0].start`);
counting from the end and `?? default` are not supported here.

The path is read exactly as the step wrote it: a trigger's output is camelCase
(`assetId`), unlike `{{…}}` in a node's settings, which also answers the snake_case
spelling. The value is checked when the run gets there; one that is missing or not a
timestamp fails the run. The step's whole output is read, so it must be under 256 KB; for
a large output, add a Transform that picks out the time and reference that.
