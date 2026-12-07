# Learn: Blocks

A manual trigger feeding one **block** — *Transcribe to metadata* (`presign-url →
transcribe-submit → wait-for-async-job → transcribe-collect → update-asset-metadata`). Open
it and the five members sit inside a labelled dashed box; that box is the block.

The middle three are how Amazon Transcribe is reached: *Start Transcription* queues the
job, *Await Transcription* parks the run until it finishes, and *Read Transcript* turns the
finished job into segments. Amazon Transcribe refuses an inline call, so the transcriber
cannot be a single inline step here.

## What to try

- **Collapse it.** Click the block's label, or switch the canvas to *Compact view* in the
  controls strip. The five nodes become one, whose only ports are what the block needs
  (the trigger's result) and what it gives (the metadata write). The trigger's edge now
  lands on the collapsed node.
- **Expand it again** with the chevrons on the collapsed node. Nothing about the pipeline
  changed in between: collapsing is a view, and the Step Function is compiled from the
  same five nodes either way.
- **Drop another one.** The palette's *Blocks* section lists every block. Drag *Transcribe
  to metadata* in again beside this one: the copy's nodes get their own aliases, and its
  metadata writer reads from its own transcriber, not this one's.
- **Save your own.** Select two or more connected nodes, right-click, *Save as block…*.

## Cost

Unlike the Pipeline Basics learning pack, this one does real work: a run is one Amazon
Transcribe batch job on the asset's audio, billed by the second of audio. That is why it
ships on its own rather than in the pack, which promises nothing external. Run it on a
short clip.
