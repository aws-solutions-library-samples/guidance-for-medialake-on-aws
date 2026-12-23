---
part: using
---

# The assistant and agents

**You want to:** ask the AI assistant to find or do something for you, understand
what it will and will not do on its own, and know where the agents, skills, prompts
and models behind it are managed.

## Open the assistant

Press the **AI Assistant** button (the speech bubbles) in the top bar, or press
**⌘I** on a Mac (**Ctrl+I** on Windows and Linux). A panel slides in from the right
and stays open while you move around the app; you can widen or narrow it by dragging
its edge.

The panel opens on your latest conversation. The arrow at its top left goes back to
**Chat Sessions** — your earlier conversations, grouped as **Today**, **Yesterday**,
**This Week** and **Older**. From there:

- **New Session** starts a fresh conversation.
- **Search sessions...** filters the list by title.
- Hover a session to **Rename Session** or **Delete Session**. Deleting asks for
  confirmation and cannot be undone.
- A dot on a session means a reply arrived that you have not read yet.

Inside a conversation the header shows its title, how many messages it holds and
when it was created, and — once the assistant has produced images or video — a
**Media** count that opens **Media Assets**, a gallery of everything generated in
that session.

## Ask from any page

Most pages have an **Ask the assistant** box at the bottom. Type a question and press
Enter: the assistant starts a **new** conversation with it and the panel opens on that
conversation. Shift+Enter adds a new line, and Esc clears the box. **⌘I** / **Ctrl+I**
puts the cursor in the box from anywhere.

Above the box a chip says what the question will be about: the asset you are viewing,
the pipeline or collection you have open, or the search on screen. Remove the chip with
its × to ask without it. Type **#** to mention something else by name, for example
`#asset:` followed by part of its title; pick it from the list and the assistant is
told exactly which item you mean.

The box is hidden while the panel is open (the panel has its own box), and on the
video editor, the review workspace and the full-page conversation. To hide it
everywhere, press the eye button in the box. The first time you do, a notice says how
to bring it back, with an **Undo** button.

To show or hide the box later, use any of these:

- your user menu (the avatar at the bottom of the side bar): **Show assistant box** or
  **Hide assistant box**;
- the command palette: press ⌘K / Ctrl+K, type "assistant" and press Enter;
- **Show the "Ask the assistant" box** under **Quick Settings** on your profile page.

⌘I / Ctrl+I still opens the assistant when the box is hidden.

## Ask

Type in the box at the bottom and press Enter. While the assistant is working, the
send button becomes a stop button; press it to cancel the reply.

You do not need to explain where you are. With every message the assistant is sent:

- the page you are on, and what that page is showing,
- what is selected in your **asset bin**, if anything.

So *"summarise this video"* on an asset page, or *"run these through the thumbnail
pipeline"* with assets in the bin, means what you expect. See
[Assets](12-assets.md) for the bin.

Questions that relate people, places and media are answered from the entity graph rather
than by keyword search, for example *"show me all assets in a location where both Joe
Calloway and Warren Ashby are"*, *"when do these two appear together?"* or *"which places
is she mentioned with?"*. The assistant answers with the places, the assets and the
moments with their timecodes, and a card under the reply lists the moments, each linking
to the player at that time. If a name matches more than one person, it asks which one
you mean.

The same works for topics and organisations, and across several steps: *"show me the
moments about interest rate policy"*, *"who takes part in the interviews about Christine
Valdermoor?"* or *"which topics do the interviews with Northwind journalists cover?"*. A
topic is usually tagged on an interview, so its moments are the interview's moments. Follow
up in your own words (*"which of those places also come up elsewhere?"*) and the assistant
builds on its last answer.

When interviews carry viewpoints in their metadata (who said what, on which topic, with the
recorded date), you can ask how a view changed over time and compare people: *"how have
Mateo Ilves's views on AI regulation changed in his interviews with Priya Raman?"*, then
*"and with Owen Hartley?"* and *"does he tell them different things?"*. Answers follow the
recorded dates, quote what was said, and say plainly when no view was recorded.

When the same person or place is recorded under more than one name, such as "Whitcombe" and
"Garrett Whitcombe", the assistant searches both when you ask for every moment, and tells you
which names it joined. It never joins names that clearly belong to different people.

Every reply can be copied or regenerated from the small buttons under it. After you
regenerate, the arrows under the reply step between the versions.

Closing the panel does not stop a reply. If one finishes while you are looking at a
different conversation or page, the session gets an unread dot and a notice —
**Assistant finished replying** — offers **View** to jump straight to it.

## What the assistant shows you while it works

The assistant answers by calling tools: searching assets, reading an asset, invoking
a model, and so on. Each call appears in the conversation as a card with the tool's
name, its **Arguments** and its **Result** (or **Error**). Expand them when you want
to check how an answer was reached rather than take it on trust.

Assets a tool touched appear as small asset cards you can open.

Until the first words of a reply arrive, the reply shows **Thinking…** with a spinner.
While a tool runs, its own card shows that instead.

When you reopen a conversation, its tool calls are shown as history and are not run
again. A call that never got a result, because the reply stopped before it finished,
reads *"Restored from an earlier visit to this chat; not run again."* So reopening a
chat never repeats canvas edits. Ask again if you still want them.

## Approvals and action cards

The assistant acts with **your** permissions, through your signed-in session. It
cannot see or change anything you could not.

Some tools are gated. When the assistant wants to run one, the conversation shows an
**Approval required** card: *"The assistant wants to run …. Nothing has been changed
yet."* with the exact arguments. Nothing happens until you press one of its buttons;
declining is recorded as the tool's result.

Proposals that change what you are looking at arrive as **action cards**, in a strip
below the conversation rather than inside it, so they stay in view however many
messages follow. A card names the action, summarises it, and shows its payload.
Depending on the action:

- **Apply** (or **Approve**) — nothing happens until you press it.
- **Applying automatically…** with **Apply now** — for actions the platform marks as
  safe to run unattended, such as pure navigation, which changes no data and the
  browser's Back button undoes. It goes after a short countdown, which you can cancel
  by closing the card. The assistant's reply says it is taking you there; the page
  changes when the countdown ends.

A card you have applied stays, marked **Applied**, until you close it with its ×
(**Dismiss proposal**). Closing an unapplied card simply drops the proposal.

What the app does when you apply, by kind of action:

| Proposal | What happens |
|---|---|
| Go somewhere | The app navigates to the page or opens the asset. |
| Search or filter | The search page opens with the query or filter set. |
| Open the canvas | The canvas opens, for a new pipeline or the one named. |

On the canvas the assistant edits the pipeline directly, without a card for each change.
It asks on a card before it saves, deploys or runs a pipeline, and before it creates or
publishes a prompt. It can also find assets, add them to the Asset Bin, and run a deployed
pipeline on them. When a run fails, it can read the failed step's error, settings, input, output and logs, fix the pipeline and run it again. [Building on the canvas](04-canvas.md#the-ai-assistant)
covers that flow.

Work the assistant does for you on the server — starting a pipeline run, for
example — happens through its tools, and the gated ones stop at an **Approval
required** card first. A run it starts is in **Workflows → Executions** like any
other ([Running and watching](09-running.md)).

## Keep what it generates

Images or video the assistant generates are previews until you keep them. The card
offers:

- **Save to library** — a new asset. When the media was made from existing assets it
  reads **Save to library (linked)**, and the new asset records what it was made from.
  **Save unlinked** skips that link.
- **Add as representation** — the same content in another container, added to an
  existing asset rather than creating a new one.
- **Save as version** — a new version of one representation of an existing asset; the
  previous one is kept. You pick which representation.

A saved item may say it is still being registered or held for duplicate review; it
shows up in **Assets** once that finishes.

## Agents

**Workflows → Agents** lists your tenant's agents and the platform's **System** agents.
An agent is a name and its capabilities; what it does comes from its published versions.

- Use **Search agents...** and **Status** (**Draft**, **Active**, **Disabled**,
  **Retired**) to narrow the list.
- **Create Agent** asks for a **Name** and optional **Capabilities** (comma-separated,
  such as `search, tagging`); other agents delegate to this one by capability.
  Instructions, models, skills and tools are set when you publish the first version.
- **Usage & cost** shows spend across all agents: by agent, by dimension (model
  tokens, runtime, memory, gateway calls) and the most recent invocations. The
  invocation list works the same way as the one under **AI models → Usage**; see
  [Invocation history](#invocation-history).

An agent's own page has these tabs:

- **Versions** — every published version, each with its **Instructions**, models, the
  **Skills** assigned to it and its **Direct Tools**. **Publish version** creates a new
  one; pick tools in the tool picker, which lists active tools grouped by server with a
  search box and **Show selected only**. A tool that was removed since shows under
  *Selected tools that are no longer available*. **Make default** chooses the version
  new chats use.
- **Deployments** (platform operators only) — each version's runtime deployments, their
  traffic weight, tenant routing and health. A deployment names a runtime profile, and a
  profile's framework is Strands or LangGraph. Moving an agent between the two is a matter
  of adding a deployment on the other profile and setting the weights. Nothing changes for
  the people or agents that call it.
- **Monitoring** — recent invocations and each run's status.
- **Cost** — what the agent has spent, by dimension, over a period you choose.

Media Lake ships a **LangGraph Summariser** system agent that offers the `text.summarise`
capability; other agents can delegate summaries to it.

The header has **Rename**, **Disable** / **Enable** and **Retire**. A retired agent
stops accepting new runs and cannot be used again. System agents can be read, not
changed.

## Skills

**Workflows → Skills** opens the **Skill Registry**. A skill is a set of instructions,
optional reference files and the tools it requests, written to the
[Agent Skills](https://agentskills.io) standard. Filter by **Origin** (**Platform**,
**Tenant**, **Team** or **Personal**) and search by name. Retired skills are hidden until you tick **Show retired skills**.

- **Create Skill** takes an **Owner** (tenant, team or personal, as your tenant's policy
  allows), a **Name** (lowercase letters, numbers and single hyphens, up
  to 64 characters; it cannot change later), a **Description** and **Instructions**,
  and the **Requested tools**. The description is what an assistant reads to decide
  when to load the skill, so say what the skill does and when to use it.
- **Import SKILL.md** takes a `SKILL.md` and the text files of its `references` folder,
  or a whole skill folder. Only `references/*.md` and `*.txt` files are kept.

A skill's page shows its **Current Version**, **Instructions**, **Reference files**,
**Requested tools**, **License**, **Compatibility** and any **Authoring advice**.

- **Publish Version** saves a new version. **Make this the default version** is ticked
  unless you untick it; **Make default** on any version changes it later.
- **Assigned to assistants** lists the agents that can load the skill, and assigns it to
  more. Team and personal skills need no assignment.
- **Export SKILL.md** downloads the skill in the standard format.
- **Retire** removes the skill from every assistant it was assigned to (the dialog says
  how many); agent versions that already use it keep their pinned version.

When a skill is used in a chat, the steps show *Used the … skill*.

## Agents and tools (administrators)

**Settings → Agents and tools** is where a tenant administrator manages what agents may
use.

- **Catalogue** — the tools and MCP servers available to agents.
- **Our MCP servers** — **Add MCP server** asks for a name, the server address
  (`https://…/mcp`) and how the server is signed in to: **No sign-in**, **API key**,
  **Each user signs in** or **Machine credentials**. **Add and check** tests that the
  server is reachable over HTTPS and lists its tools. A server's page has **Tools**,
  **Assistants**, **Activity** and **My connection** tabs. **Suspend**, **Reactivate**,
  **Re-sync** and **Retire** are in its actions; retiring stops its tools at once and
  removes it from every assistant it was assigned to.
- **Policy** — who may add MCP servers and skills, what to ask a person about first, what
  assistants may do in the app, and **External MCP clients** (see below).
- **Approvals** — servers and agent actions waiting for approval.

Your own MCP servers, connected accounts and saved default models are under **Profile →
Agents and connections** (**My agents and connections**).

## Prompts

**Workflows → Prompts** holds reusable, versioned prompts: the instructions AI nodes,
the assistant and agents send to a model. The catalog searches by name and filters by
**Type**, **Tags**, **Works with** (the input a prompt takes), **Mine / All** and
**Archived**.

**New Prompt** asks for a display name, description, tags and the **type**:

- A **standard** prompt is one body with typed **variables**. Write the body in the
  editor; writing a variable's name between double braces places it, and the editor
  completes the braces as you type and highlights what you placed. Each variable has a type (text, number, boolean, list,
  JSON, an image, a video, an audio, a file, or a **voice**, **character** or **style**
  from a reference library), whether it is required, and for media a **purpose** (the
  source to describe, a reference to match, a style, a mask, a first or last frame…) and
  how many items it takes. A media variable the body never places is still attached, by
  purpose. The **Output** and **Settings** sections show only what the prompt
  **produces** (text, JSON with a schema and a strict switch, image, video or audio) and
  the settings that output takes.
- A **segmentation** prompt cuts a video into time-coded segments. Its editor is a set of
  **definition cards** (what one segment is, how long, which fields each segment reports,
  reference images) rather than a body, and the same definitions run either on a video
  model or on the transcript's cues by switching the **time source**.

**Save draft** keeps your work; validation runs on every save and lists what is wrong.
The **playground** on the right runs the draft or any published version: fill the
variables (pick an asset for media, a collection for a library), choose a model, and the
verdict says whether the prompt **works**, **works with adaptations** (what the model
cannot do exactly, and what runs instead) or **cannot run** on that model. The estimated
cost shows before an expensive run and, above the tenant's threshold, asks you to confirm.
Recent runs stay in the pane for comparison.

**Publish version** computes the bump from what changed: a wording change is a patch, a
new optional variable is a minor, a removed or renamed variable or a changed output is a
major. The dialog shows the signature difference, the pipelines bound to older majors,
and lets you move **labels** such as `stable` to the new version; `latest` always points
to the newest version and cannot be moved by hand. Pipeline nodes bind to **Latest N.x**
(every compatible version of a major), a label or an exact version, and show an
**update available** badge when a newer fitting version exists. **Archive** hides a
prompt from pickers and refuses edits; it is purged after thirty days unless restored.

### Reference libraries

A **voice**, **character** or **style** collection (see [Collections](14-collections.md))
is a reference library: its assets are what a prompt variable of that type offers. Some
providers need the library **prepared** first (a voice cloned, reference images uploaded):
the collection page shows **Prepare for {provider}** with its status, and a **stale** badge
once the items change after preparation. Libraries are off for a tenant until an
administrator turns them on under **Settings → General → Reference libraries and run
costs**.

### Prompts in chat

In the assistant, the book button next to the message box, or typing `/prompt` (optionally
followed by search words) and pressing Enter, opens **Use a prompt**. Pick a prompt, fill
its variables (media is pre-filled from your Asset Bin), and the dialog says whether the
assistant will **apply** the prompt itself or **run** it on a model; a switch forces a run
and lets you pick the model. A run is a paid call, so the assistant asks you to approve
it first.

## AI models

**Workflows → AI models** decides which models answer. Its tabs:

- **Aliases** — stable names callers use. One route is a passthrough; several
  prioritised routes form a router, with a strategy such as **Priority order**,
  **Cost optimized**, **Latency optimized** or **Weighted split**. **Create alias**
  asks for a **Display name** only; the alias ID that pipelines, agents and templates
  reference is derived from it (*Fast Chat (EU)* becomes `fast-chat-eu`), shown as
  you type, and never changes afterwards.
- **Models** — the synced model catalog.
- **Providers** — where models come from. **Onboard Provider** takes a **Provider
  type** and a **Display name**; the provider's ID is its type (`bedrock`,
  `twelvelabs`, …), so each type can be onboarded once. Key-based types need an
  API-key credential, created first under **Workflows → Integrations**; **Sync
  models** refreshes a provider's catalog. Bedrock is set up automatically on first
  sync.
- **Policy** — **Open**, **Allowlist** or **Blocklist**, whether models whose provider
  may train on prompts are allowed, and **Require a named alias for every invocation**.
- **Usage** — invocations, tokens and cost. The invocation list is described under
  [Invocation history](#invocation-history).

The page needs permission to read models; without it the rail item is hidden or the
page refuses. See [Users, teams and permissions](21-users-teams-permissions.md).

### Invocation history

The invocation lists on **AI models → Usage** and **Agents → Usage & cost** read from
three places, fastest first. Recent invocations appear instantly. A wider window is
searchable. All history is kept in long-term storage.

- **Load more** fetches the next page. Search and the column filters apply to the
  rows already loaded, so load more before deciding something is missing.
- When the instant view has nothing for your filters, the list offers **Search recent
  history**. If that also comes back empty, it offers **Search long-term storage**.
  These steps are never taken automatically, because a long-term search is slower and
  costs more.
- Rows from long-term storage are labelled: *Showing results from long-term storage.*
  They are complete, but they arrive as one page, so narrow the date range to see
  older runs.

## Use Media Lake from Claude or Amazon Quick

**AI assistants** ([open](app:/settings/ai-assistants)) connects an assistant you already
use to this Media Lake. The assistant signs in as you, in your browser, and can then
see and do what you can, within the tools your tenant allows: the same tenant, the same
permissions, for reads and for the few writes (tagging, running a workflow, generating
media). Nothing on the page grants anything, so every signed-in user can see it.

MCP clients are off for a tenant until an administrator turns them on. The page says
whether they are on and how many tools are allowed; an administrator sees **Turn it on**
or **Choose the tools**, which open **Settings → Agents and tools → Policy → External
MCP clients**. The first time they are turned on, the tools and permissions the Claude
plugin needs are preselected.

- **Claude Desktop and claude.ai.** Download the plugin ZIP from the page, then in
  Claude: Customize → Plugins → Upload plugin. Open the plugin, go to **Connectors**,
  and choose **Connect** next to *media-lake*. Sign in to Media Lake, read what Claude
  will be able to do, and choose **Allow**. The ZIP contains this deployment's address
  and Claude's skills for searching, reading metadata, playing, collections and comments; it
  contains no credentials.
- **Claude Code.** Unzip and run `claude --plugin-dir ./media-lake`, then `/mcp` →
  *media-lake* → **Authenticate**.
- **Amazon Quick.** A Quick administrator creates a connector (Connectors → Create →
  MCP) with the **MCP endpoint** URL shown on the page, chooses user authentication,
  and shares it. Each person signs in to Media Lake once.

What the assistant can do once connected: search assets, moments and people; read an
asset's metadata, transcripts and tags; hand you a link that opens Media Lake's player
at a moment (playback happens here, after you sign in; the assistant never receives the
media); list your collections and what is in them, search inside one collection, put assets or clips in your collections and take them out, and create new ones (the assistant cannot change who a collection is shared with, its rules or its types); read and post
comments on an asset, a moment or a clip; change an asset's title or description; and tell
you who it is connected as and what it may do. Before any write it asks you first, and it
can only do what your own Media Lake role allows.

In Claude Desktop and claude.ai the player shows in the conversation. Use **Mark in** and
**Mark out** to pick a clip, then **Comment** or **Add to collection**; **Show comments**
lists the thread, and a click on a time jumps there. Claude asks before each write. To
stop Claude asking before every read, open Customize → Connectors → media-lake and set
**Read-only tools** to **Always allow**.

To disconnect, use the assistant's own settings (Claude Desktop: the plugin's Connectors
tab; Claude Code: `/mcp`). That revokes its access to Media Lake.

- **"Authentication required."** The connection expired or was revoked. Reconnect from
  the same place you connected.
- **"FORBIDDEN: your Media Lake account does not have permission…"** The assistant hit
  a limit you have too. Ask an administrator for the permission.
- **"POLICY_DENIED".** Your tenant has not turned on MCP clients, or does not allow that
  tool. Ask an administrator to turn them on or to allow the tool.
- **Results are from the wrong tenant.** The assistant acts in your *active* tenant.
  Switch tenants in Media Lake, then reconnect.
- **The page says MCP client access is not enabled.** The deployment was configured
  without it; an administrator can turn it on.

## When it goes wrong

- **The panel says "The assistant is not available in this environment yet."** The
  deployment has no assistant runtime configured. An administrator has to enable it;
  nothing you do in the panel will change that.
- **The panel says "Loading assistant…" and stays there.** The assistant's runtime
  configuration has not loaded. Reload the page; if it persists, report it.
- **An action card was applied but nothing visible changed.** Only navigation,
  search and filter, and canvas proposals have a handler in the app; anything else is
  logged and not acted on. Ask the assistant to do it a different way, or do it
  yourself.
- **The assistant says it cannot edit the pipeline.** The canvas is not open, or you
  left it while the assistant was working. Open the canvas and ask again.
- **"This generated media is no longer available — it was not saved to the
  library."** Generated previews are not kept. Generate it again and save it this time.
- **"Failed to delete the session" / "Failed to rename the session".** The change did
  not reach the server; the list is unchanged. Try again.
- **The assistant cannot find or change something you can see elsewhere.** It works
  through your permissions and only on what you can reach; check that you can open the
  item yourself, then ask again with its name or from its page.
- **Creating an agent or skill fails.** The dialog shows the server's reason under
  the buttons ("Failed to create agent" when it gives none).
- **An agent has no Deploy button.** It is a system agent, or its working revision
  has no changes to deploy.
- **A provider cannot be deleted.** Its models are used by aliases; the dialog lists
  them. Remove those references first.

Next: [Templates](19-templates.md).
