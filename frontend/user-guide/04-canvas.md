# Building on the canvas

**You want to:** build or change a pipeline by hand — add nodes, connect them,
configure them, try it, and get help from the assistant.

Open **Workflows → Canvas** for a new pipeline, or open an existing one from
**Pipelines**.

## The palette

The panel on the right lists what you can place. Open it with the arrow on the
canvas's right edge; search filters everything in it.

- **Blocks** come first — saved groups of nodes that do one job together. They
  have their own chapter: [Blocks](04a-blocks.md).
- **Recently used** nodes, when you are not searching.
- Every node in the catalog, grouped by category.

Hover a node for a card that says what it is and what it trades in — **Needs** (the
inputs it takes) and **Gives** (what it produces), each with its kind — plus its
current version and how many presets it has. Drag it onto the canvas to place it. A
new pipeline needs exactly one trigger (chapter 6) and at least one other node.

## Nodes on the canvas

Each node shows its title. Behind the title is its **alias** — the short name other
nodes use to refer to it (`{{nodes.<alias>.output.…}}`, chapter 5). A node placed
from the palette takes its alias from its title (*Transcribe Audio* becomes
`transcribe_audio`), and a copy gets a numbered one (`transcribe_audio_2`). The
canvas does not show aliases on the node yet; **Insert a reference** writes them for
you, so you rarely need to know one.

Parameters marked to show on the **face** appear as small editable chips on the
node itself. Everything else is in the settings — double-click the node, or use the
gear that appears when you hover it.

**Right-click** a node for its menu: settings, duplicate, copy, save as block, and
delete.

### Compact view

When a pipeline is too big to read, switch to **Compact view** with the rows button in
the control strip at the bottom left. It hides each node's preview, pinned
parameter chips and version line, and keeps the title and the ports — what you need
to follow the flow. It is a view setting, remembered for you; it changes nothing
about the pipeline. **Comfortable view** brings the detail back.

Compact view also collapses every [block](04a-blocks.md) to a single node.

### Arranging nodes

Drag nodes wherever you like; **Save** keeps the arrangement, and the pipeline opens
that way next time. **Auto-organize layout** in the control strip at the bottom left (or **⇧L**) lays the whole
graph out left to right in one step; like a drag, it is kept only when you save.

A pipeline whose nodes overlap — most often one just imported from a template —
opens already organized. That is not an edit: nothing is saved until you save.

Moving nodes never changes what a pipeline does, so a save that only moved nodes does
not create a new version, does not need a redeploy, and survives a template update —
the update keeps your arrangement and places only the nodes it adds.

## Ports and edges

Each node lists its **ports** in rows: inputs on the left, outputs on the right.
Every port shows a small glyph and a chip naming its **kind** — `audio`, `image`,
`data`, `text`, `job`, `any`, and so on — or, where the node says more precisely, its
**shape** (`face_clusters`, say). Failure outputs sit apart under a dashed line: they
are where a run goes when the node fails, not a result. The steps you connect there
run one after another and read the error as their input (`{{nodes.<alias>.output.error}}`
and `.cause`); then, by default, the run still ends **failed** with the node's original
error, so alerts and retries see what happened. Set the failing step's **If this step
fails** to *continue* and the run carries on where the step would have gone instead,
recording a `StepFailureHandled` event (source `media-lake.pipelines`) that
notifications, audit and other pipelines can react to. Steps that run after it must
then use a join policy that tolerates a failed input (below), because the failed step
wrote no output. Those steps must run only on failure: they
cannot also take input from steps that run on success, branch, or have failure
outputs of their own, and nodes that run as containers or wait for a callback or a
review cannot connect their failure output yet. The save tells you which rule a
connection breaks.

**Hover a port** for its card: what the kind means, and, on an output, the **fields
you can reference** from it. Those are the paths you write after `output.` in a
`{{nodes.…}}` reference (chapter 5). An output that has not declared its fields says
so; its reference page under **Outputs** describes it in prose instead.

**Connect** by dragging from an output (right) to an input (left). While you drag,
inputs that cannot accept the output dim, and hovering one tells you *why* — "Source
Audio accepts audio; Transcript carries text". `any` accepts everything; a trigger
connects only to another trigger's input.

**Hover an edge** to see what actually crosses it: the `{{nodes.…}}` references the
downstream node makes to the upstream one. An edge that carries none is only
ordering — "run this after that" — and says so. This is worth knowing: an edge does
not by itself pass data into a parameter. The references do. Chapter 5.

Delete an edge by selecting it and pressing Delete, or with the ✕ that appears on it.

## The settings panel

Double-click a node, or use its gear. The panel edits a draft of the step: nothing
changes on the canvas until you press **Save**, and nothing reaches the server until
you save the pipeline. **Save** puts every change you made in the panel on the canvas
at once, and one **Undo** takes all of it back. **Revert** returns the draft to how it
was when you opened the panel; **Cancel**, **Close** and Escape ask before discarding
unsaved changes.

The header shows the step's name and node version, the node's summary, the number of
fields shown on the node card, and the preset picker. The **⋯** menu has **Save as
preset** and **Reset to node defaults**, which resets the node's parameters only.

**Parameters.** The parameters come in groups:

- **Required** lists every parameter the step needs now. **Must set** has no default
  and stays marked until you fill it; **Pre-filled** has a default you can keep. A
  parameter that is required only in some configurations says so ("Required when
  Modality is Text").
- The node's own sections follow, then **Other options**. Closed groups name the
  values you changed.
- Each box shows the default, with **Use default** when you have changed it, one line
  of help with **More** for the rest, and a pin that shows the field on the node card.
- A parameter that does not apply in this configuration is shown as a fact with the
  reason, and **Change <field>** takes you to the field that decides it.
- A value the node works out for itself is a line under the field it depends on, not
  a field of its own. When a change stops an output that has links ("changes this
  step's output from Async job to Embeddings"), the box says which links Save will
  remove, with **Keep** to undo the change. Save asks before removing them.

**Insert a reference.** Text fields have **Insert reference** when the step has
anything upstream. It lists the steps this one can read from, nearest first, with each
one's declared fields; choosing one writes the `{{nodes.<alias>.output.<path>}}` for
you. A field that holds exactly one reference shows it as a chip naming the step and
the field; inserting replaces it, and **Clear** empties the field. A field that mixes
text and references keeps the text, and inserting adds to what is there. In a JSON
field the reference replaces an empty value or a value that is already a single
reference, and otherwise goes in where your cursor is. A reference that can never
resolve (a step that does not exist, the step itself, a later step, a step inside a
Map) is an error and blocks Save; a reference to a step that is not upstream is a
warning ("Runs only if <step> has finished first").

**Settings.** Every step has a **Step name**, what the canvas and run history call it,
and a **Reference name**, what other steps use to read its output. Changing the
Reference name shows how many references Save will update, and Save rewrites them all.
Changing the Step name never changes the Reference name. A step that something feeds
also has **Run this step when**:

| Choice | The step runs when | A failed input |
|---|---|---|
| Every input succeeded (default) | all its inputs succeeded | fails the run |
| No input failed and at least one ran | at least one input ran, typically the branch that was taken | fails the run |
| At least one input succeeded | at least one input succeeded; if none did, the run fails with `JoinNotSatisfied` | does not fail the run |
| Every input finished, even if some failed | all its inputs finished | does not fail the run |

With the last two, a failed input still retries first; only a failure that remains is
tolerated and recorded as a `StepFailureHandled` event, and that input writes no
output, so a `{{nodes.<it>.output.…}}` reference to it needs a fallback (chapter 5).
An input can only tolerate its failure when every step it feeds does, it is a plain
step (not a branch, a review, a container or a Delay), and its failure output is not
connected. The save names the step that breaks one of these.

**If this step fails** is a choice once the step's Failure output is connected: fail
the run, or run the failure output and continue.

**Time limit and retries** belong to the step. The **Timeout** is how long one attempt may
run (a Lambda step at most 900 seconds). **Retries** (0 to 5) apply to failures the node
does not classify; throttling, timeouts and transient errors retry on their own schedule.
Left at the default, a step retries as many times as the pipeline says, or, when the
pipeline says nothing, as many as its node does; the box shows which. **First retry
after** and **Then multiply the wait by** shape the wait between retries (30 seconds, then
twice as long each time, unless you change them). **Note** is a line for whoever reads the
pipeline next. A changed time limit or retry count takes effect when the pipeline is
deployed.

**Compute** sizes one step without changing its node. A Lambda step offers the vCPU rungs
(1, 2, 4 or 6 vCPU, with the memory each one gives); a container step offers the vCPU
tiers, keeping the node's memory where the tier allows it. The first choice is always
the node's own sizing, and picking it stores no override. A GPU job or an AgentCore step
shows its sizing as a fact. The new size is applied on the next deploy, and a second
deploy with nothing changed leaves the step as it is. Renaming a step's **Reference
name** replaces its function under the new name on the next deploy.

**Docs.** The node's ReadMe; its **Outputs**, with whether each output fires for the
values in the draft, what it is linked to, and a copy button for each field's
reference; and its **Change Log**, newest first, with the version the step uses
marked.

**Language.** A node's text (its title, summary, field labels and help, outputs,
ReadMe, release notes and preset names) follows the app's language when the node ships
a translation, and falls back to English for anything it does not translate. Step names
and references stay in English, so a pipeline reads the same for everyone.

**Presets.** Some nodes ship presets: named, ready-made parameter sets (a web proxy at
2048px, say). Choose one from the preset picker in the header; it fills the draft, and
Save applies it. You can also save the draft as a preset for reuse. Blocks have
presets of their own that can reuse these: see [Blocks](04a-blocks.md#presets).

## The Variables panel

Pipeline variables are values you define once and reference from many nodes as
`{{vars.<name>}}`: a bucket prefix, a model id, a threshold. Open the **Variables**
panel from the canvas toolbar to add one: name, type, default, and optional
validation (min/max, pattern, allowed values). The default can be overridden per
environment and per run — chapter 5 explains the precedence.

## Save

**Save** writes the pipeline (as `draft` if new; as an edit if it was deployed).
Saving does not deploy. A deployed pipeline that has unsaved-or-undeployed changes
shows the *redeploy needed* banner; chapter 8.

**Save is also the check.** It validates the whole graph against the catalog, and a
pipeline that does not validate is not saved. When that happens:

- a notice lists each problem, led by the node it is about — *"Transcribe Audio (2):
  Required input 'audio' on node 'transcribe_2' has no incoming connections."* — and
  stays until you close it;
- each node with a problem gets a red ring and a warning in its title bar; hover the
  warning to read its problems;
- **Show on canvas** zooms to the nodes involved.

Fix a node — edit its settings or connect its input — and its warning clears.
Dragging it does not, because moving a node does not fix it. The save before **Test
Pipeline** and **Deploy** report problems the same way.

## Test Pipeline

**Test Pipeline** (toolbar) runs the canvas *as it is now* without deploying it:

1. It saves the canvas, then snapshots it into a draft — an immutable copy that does not count as a version.
2. It starts an ephemeral test run from that draft.

You pick the asset(s) to run on in the dialog. Test runs appear in **Executions**
like any other, labelled as tests. Use this constantly: it is the fast loop.

## The AI assistant

Open the chat panel (right edge) while the canvas is open, on a new or an existing
pipeline. Ask in plain language, for example *"build a pipeline that describes every
uploaded image and saves the description"* or *"add a thumbnail step after the copy"*.

The assistant edits the canvas directly while you watch:

- It adds, connects, changes and removes nodes, and fills in their settings, using the
  real node types and port names from your catalog.
- After each set of edits it validates the pipeline, the same checks Save uses plus each
  node's own settings. Problems show on the nodes, ringed in red, and the assistant fixes
  them in its next step.
- It works in small steps and tells you what it changed. You can keep editing too; it
  reads the canvas again before its next change and builds on yours.

You do not approve each edit. Each step the assistant takes is one **Undo** (⌘Z /
Ctrl+Z), so you can step back through its work.

"Pipeline" and "workflow" mean the same thing to the assistant.

**Prompts.** When a step needs a prompt (an Analyze Image or Analyze Video node, for
example), the assistant lists the prompts you can use, suggests the ones that fit, and
asks you to pick one or to have it write a new one. If you want a new one, it creates and
publishes it (you approve each of those on a card) and sets it on the node.

**Save, deploy and run.** The assistant asks first, on a card in the chat, before it saves,
deploys or runs the pipeline. Approve or decline on the card; sending a new message or
pressing Stop declines any card still waiting. The save card offers **Don't ask again**;
deploy and run always ask. Deploying takes a few minutes and the assistant waits for it to
finish. If you leave the canvas, the assistant can no longer edit, save or deploy the
pipeline; it offers to open the canvas again.

**The Asset Bin.** Ask the assistant to find assets and it searches, then adds the ones you
mean to the Asset Bin. It can then run a deployed pipeline that has a manual trigger on the
assets in the bin, after you approve the run card. Progress shows in the bin's activity
view. For example:

> *"create a pipeline that I can trigger manually that will take the assets from the bin
> and create a 150 word description using Claude and then updating the description of the
> asset"*

followed by *"save and deploy it, then find two image assets, add them to the bin and run
the workflow on them"*.

**What it checks for you.** For a step that calls a model, the assistant picks a model this
deployment can run. For transcription, embeddings, frames or faces it follows the shipped
pipeline templates, and for a human review step it picks a review type. Ask it to delete a
pipeline and it does so after you approve on a card.

**When a run fails.** Ask the assistant why, for example *"the last runs of this pipeline
failed, find out why and fix it"*. It finds the run and the step that failed, and reads
that step's error, the settings it actually ran with, what it received and returned, and
its logs. It tells you the cause and the evidence before it changes anything. When the
fix is in the pipeline (a setting, a connection, a prompt), it makes it, saves, deploys and
runs it again on the same assets, asking on a card before each save, deploy, run and
prompt change. Then it checks the new runs and the result. When the cause is outside the
pipeline, such as storage or model access, it says so and does not change the pipeline.
It reads logs only if you can read them yourself.

## When it goes wrong

- **Save is refused and a node is ringed in red.** Hover the warning in its title bar for the reason, fix it, and save again. The codes below are the common ones.
- **`PIPE_009` / `PIPE_011`.** A required input has no edge (`009`), or an edge names an output handle the node does not have (`011`) — typically after a node version change renamed a handle. Reconnect using the port names on the node, or its reference page.
- **`PIPE_014`.** A node type on the canvas is not in this deployment's catalog (usually a pipeline imported from elsewhere). Replace or remove the node.
- **`PIPE_NODE_RANGE_UNRESOLVABLE`.** The node's version range cannot be satisfied by this catalog — the message names the node, the range, and the versions available. Choose one of those with **Update to** in the step's **Docs › Change Log**.
- **An input will not accept your drag.** Hover it while dragging: the card says which kinds it takes and which the output carries.
- **Insert a reference is missing.** It appears only on text and JSON parameters, and only when the node has something upstream. Connect the node first.
- **The assistant's edit was refused.** The assistant sees the same reason you would (an unknown node, a port that does not fit, a setting the node refuses) and usually corrects it in its next step. If it keeps failing, undo its edits and ask again more specifically.
- **A card says the assistant wants to save, deploy, run, or create or publish a prompt.** Nothing has happened yet. Approve to go ahead; decline and the assistant stops and asks what you want instead.
- **"Redeploy to apply" shows after you save.** The saved pipeline differs from what is deployed. Deploy again, or ask the assistant to.
- **A step failed with "`<setting>` config field is required".** Nodes now run with their declared default when a required setting is left empty; deploy the pipeline again so its nodes pick this up.
- **`PIPE_035`.** A node's setting is missing, is not one of the allowed options, or is out of range. The message names the node and the setting.
- **A Test run never appears.** Test Pipeline needs at least a trigger and one node with all required parameters set; the dialog says which are missing.

Next: [Blocks](04a-blocks.md).
