# Manual Trigger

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
