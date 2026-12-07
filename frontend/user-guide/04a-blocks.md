# Blocks

**You want to:** reuse a group of nodes that do one job together — a transcription
and the metadata write that follows it, say — instead of placing and wiring them by
hand every time.

A **block** is a saved group of nodes: the nodes, the connections between them, and
the values they read from each other. Dropping one places all of it at once. The
fastest way to see one is to import **Learn: Blocks** from **Templates** and open it.

A block is a way of *building* pipelines, not a different kind of step. Once
placed, its nodes are ordinary nodes: they run exactly as if you had placed them one
at a time, and they appear individually in **Executions**.

## Where blocks come from

- **Built in.** The palette's **Blocks** section lists blocks shipped with Media
  Lake — *Transcribe to metadata*, *Speaker diarization*, *Align words (async)*,
  *Split sentences (async)*. These are shapes the shipped pipelines already use; several
  shipped pipelines open with them already grouped.
- **Your own.** Select two or more connected nodes, right-click one, and choose
  **Save as block…**. Name it and save. The dialog shows what will travel —
  the nodes and the connections *between* them — and what will not: connections to
  nodes outside the selection, which you reconnect after dropping.

Hover a block in the palette for its card: what it **Needs** (the inputs nothing
inside it feeds), what it **Gives** (its outputs nothing inside it uses), and the
nodes it is made of, with their versions.

## Dropping a block

Drag it from the palette onto the canvas. The nodes land together, in a dashed box
labelled with the block's name.

Each placed node gets its own alias, and the references between them are rewritten
to match — so a second copy of a block, dropped beside the first, reads from *its
own* nodes, not the first copy's. A reference to something *outside* the block — the
trigger, say — is left as it was.

**Connecting it.** A block usually needs something from upstream, and the pipeline
will not save until it has it. So when you drop one, a prompt opens beside it: one row
per input the block needs, each with the likeliest source on the canvas already
chosen. If another copy of the same block is already on the canvas, "likeliest"
means whatever feeds that copy; otherwise it prefers an exact type match, and an
output that is not already used inside another block. Check them and choose
**Connect**, or **Skip** and draw the edges yourself.
Only sources that can actually connect are offered; if nothing on the canvas can
feed an input yet, the prompt says so. Undo removes everything Connect drew in one
step.

## Collapsing and expanding

A block can be shown **collapsed** — one node standing in for all of its members,
whose ports are the block's Needs and Gives. Collapse one with the chevrons on its
label; expand it with the chevrons on the collapsed node.

[Compact view](04-canvas.md#compact-view) collapses every block at once, and
comfortable view expands them all. A block you collapse or expand by hand stays the
way you left it until you switch views again.

Collapsing is only a way of looking at the canvas. The nodes, their settings and
their connections are unchanged; saving, testing and deploying see exactly the same
pipeline either way. An edge you draw to a collapsed block lands on the member node
it belongs to.

## Presets

Blocks can have **presets**: named sets of settings for their nodes, applied together.
*Transcribe to metadata* ships with four — *Speech (Amazon Transcribe, en-US)*,
*Speech with auto-detected language*, *Interview (speaker-labelled)* and *Lyrics*,
which writes to its own `audio.lyrics` lane.

Choose one from the preset chip on the block's label. Every node the preset covers is
updated in one step — one undo puts them all back — and the chip shows which preset
is applied. If you then change one of those settings by hand, the chip says so —
*Interview · edited* — and goes back to *Interview* if you change it back. Applying
the preset again restores its settings.

**A block preset reuses node presets.** Where a node already has a preset that says
what is wanted, the block preset refers to it rather than repeating it, and the node's
own preset chip shows that preset afterwards. *Transcribe to metadata* sets its
transcription settings on its *Start Transcription* node directly, because that node has
no presets of its own.

**Presets change settings, never connections.** A node keeps what it was connected
to and every value it reads from another node, whichever preset you apply.

**Saving your own.** On a block you saved, the preset chip offers **Save current
settings as a preset…**. It records each node's current settings. A node that is
using a node preset keeps a reference to it, plus only what you have changed since —
so your preset stays in step if that node preset is updated.

## Changing and removing blocks

**On the canvas**, a block's label (or the collapsed node's title bar) has two more
controls, also in the right-click menu:

- **Ungroup** keeps the nodes and their connections and removes only the grouping —
  for when you want these nodes, just not as a block.
- **Delete** removes the block's nodes and every connection to them. Its label says
  how many nodes that is. One undo brings them all back.

**In the palette**, a block you saved has a pencil (rename it, or change its
description) and a bin (delete it). Deleting a block from the palette does not touch
canvases where it is already placed.

**To change what is in a block**, build the new version on a canvas, select it, choose
**Save as block…**, and under **Save to** pick the block to replace. Canvases where
the old version is already placed keep what they have. Presets whose nodes are no
longer in the block are removed.

Built-in blocks can be used, dropped, ungrouped and deleted from a canvas, but not
edited or deleted from the palette.

## When it goes wrong

- **The pipeline will not save after dropping a block.** An input the block needs is not connected — you skipped the prompt, or nothing on the canvas could feed it yet. The save names the node and rings it in red; drag an edge into the input it names.
- **A preset changed less than you expected.** A preset only sets what it names, and never changes a value one node reads from another. Open the node's settings to see the rest.
- **A second copy of a block seems to use the first copy's results.** It should not — each copy's references are rewritten when it is placed. If you *copied* nodes rather than dropping the block, check their references point where you mean them to.
- **Save as block… says it needs at least two nodes.** A single node is a node preset, not a block — use the node's preset picker instead.
- **Replace an existing block is not offered.** Only blocks you saved can be replaced. Save a new block instead.

Next: [Referencing data between nodes](05-referencing-data.md).
