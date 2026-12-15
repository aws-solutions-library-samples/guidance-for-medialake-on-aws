---
part: using
---

# Entities and schema

**You want to:** find the people, organizations and places your media is about,
add or correct one by hand, and understand the schema that decides what metadata
an asset can carry.

Two rail items cover this chapter: **Entities** and **Schema**. They are separate
on purpose — each has its own permission, so you may see one without the other.
If you see neither, you have no access to them; ask your tenant administrator
([Users, teams and permissions](21-users-teams-permissions.md)).

## What an entity is

An **entity** is something your assets are *about*: a person, an organization, a
location, and any other type your tenant has defined. Each entity has a type, a
name, optional aliases, and links to the assets it appears in. Entities also link
to each other through **relationships** — typed links, such as one between a
person and an organization.

Entities come from two places, shown as their **Origin**:

| Origin | Meaning |
|---|---|
| **AI Generated** | A pipeline created it while processing media. |
| **Manual** | Someone added it from this page. |

## Browsing entities

Open **Entities** in the rail (the address is `/metadata/entities`).
The page lists every entity as a card. Above the grid is one control row:

- **Search** — type a name, alias or attribute. Search runs on the server, so it
  also finds entities by an external ID that is not printed on the card. The count
  beside the box is the size of the current result.
- **Entity Types** — tick the types you want to see. Each pick becomes a chip under
  the row; click its × to remove it, or **Clear All** to drop every filter.
- **Filters** — the full filter panel (**Filter Entities**): **Fields**, **Origin**,
  **Identity kind**, **Verification**, **Lifecycle**, and a **Linked Assets** count
  range. A number on the button tells you how many filters are active.
  **Fields** appears once you pick exactly one entity type. It lists each field the
  type's schema marks **Filterable**, with its values and how many entities hold each
  one (for a location: Location Type, Country, Region and so on). Tick values to
  narrow the list; values of one field widen it, and each extra field narrows it.
  Each choice becomes a chip under the row. Changing the type selection clears them.
- **Fields** — which metadata fields the cards show. It only lists the types
  currently on screen.
- **Sort** — by name, date created or date modified. With one entity type picked,
  the type's **Sortable** fields are offered too. The server sorts the whole list, so
  the order holds on every page you scroll to. Entities without a value for the
  chosen field come last.
- **Appearance** — card size and layout, including **Group by Type**, which splits
  the grid into one collapsible section per type.

Click a card to open the entity's page.

Tip: a link to the Entities page that names a type (other screens use these for
"view all") arrives with that type already ticked, as a chip you can remove.

### Hidden by default: drafts and merged identities

The **Lifecycle** filter starts without *Draft* and *Merged* selected, so those
entities are not in the list until you tick them. A draft is typically a recurring
face that nobody has named yet ("Not yet identified"); a merged identity was folded
into another one and is kept so old links still resolve. Entities with no
lifecycle at all (most locations) are always shown.

## An entity's page

The page an entity opens on is designed per type. What it shows — fields, linked
assets, relationships, a map, a graph — depends on that design.

A type with no designed page opens on a **default page**, drawn in the same layout
as a designed one from what the entity holds: one list per kind of relationship it
has, largest first, then its metadata, its assets and a table or graph of everything
it is related to. Each list shows the first few rows with **View all**. Nothing
empty is shown, so an entity that holds nothing shows its header alone. If you may
design pages, **⋯** → **Design this page…** opens the view builder for that type.

On a page whose design gives the media half the header (the **Interview** and
**Scene** pages, and any view set to feature-size media), the primary asset plays
in the header with the same controls as an asset's page, in a bar below the
picture: volume, captions and speed on the left; back 10 seconds, back a frame,
play, forward a frame and forward 10 seconds in the middle; and the timecode, a
toggle that shows it over the picture, and fullscreen on the right. A highlighted
band above the scrubber marks this entity's part of the file; click it to go to its
start. The player opens at that start and stops at its end. Play again from the
end to replay the part, or click the scrubber anywhere else and play to keep
going past it. The player's keyboard shortcuts work on the page (Space to play or
pause, the arrow keys to step a frame, and so on), and it keeps its place while you
scroll. An audio file shows its waveform with the same bar, without the frame and
picture controls.

From an entity's page you can typically:

- see and open its **Linked assets**, and mark one as the primary asset;
- **Add relationship…** in the **⋯** menu links it to another entity: choose a
  relationship type and a target (**Link to another entity**);
- remove a link with the unlink button at the end of its row. It appears when you
  point at or tab to the row, on links that start at this entity, and it asks before
  removing;
- **Edit name and aliases…** in the **⋯** menu changes them.

An entity's other names are listed under its title as **Also known as**. The ids it
is known by in other systems are on the **Provenance** tab (see below).

An entity created by the web-verified lower-third pipeline also shows a
**Sources** section under its header: the date its name and type were checked
with web search, and up to three web pages that confirmed them, each with its
site and publication date. A link opens the cited page in a new tab. Entities
created any other way have no Sources section.

Administrators design these pages under
`/settings/entity-views` (**Entity views**). That
page needs both a tenant feature to be enabled and entity-view authoring
permission; without either it explains which one is missing.

## How people are matched across programmes

When the news pipelines find a person in a programme (a speaker with a name card, or a
name mentioned in the dialogue), they ask the Entity Service which person that is. Three
rules hold throughout:

- **Two real people with the same name stay two.** A name alone never joins two sightings.
- **A person who moves to another organisation stays one person.** Their earlier
  affiliations and the web pages about them count, not only the current employer.
- **Programmes processed at the same time converge on one person** instead of each
  creating its own.

For each sighting the service takes the first answer that applies:

1. **Seen before.** The same speaker in the same programme (a re-run) is the person it was
   last time.
2. **Same evidence.** A sighting carrying evidence already attached to a person is that
   person, even when the name is spelled differently or the organisation changed. The usual
   case is the same Wikidata item, or the same Wikipedia page in the same language, among
   its web sources.
3. **Same identifier or same web page** as an existing person of that name.
4. **Same organisation**, now or before, as an existing person of that name.
5. **Same programme.** A second sighting of the name in a programme that already has that
   person.
6. Otherwise a **new person** is created. When people of that name already exist and none
   of the rules above links them, the new person is marked as a possible duplicate and a
   merge review is opened.

### Merge reviews

The routed news pipeline opens a review for each pair of people it could not tell apart
(the same name, different organisations, nothing else to go on). The review waits in the
**Identity** queue, or the queue named by the pipeline's `person_merge_review_queue_id`
variable, until a member of that queue takes it ([Content reviews](16-review.md)). Until
an administrator adds members to the queue, only administrators see these reviews.
Deciding **merge** folds one
person into the other (the reviewer picks which survives): links to the merged person
resolve to the survivor, and later sightings resolve to it. Deciding **keep distinct** records that they are two
people; the pair is never proposed again. Undecided, the pair stays marked as a possible
duplicate.

### Undoing a wrong merge

A merge cannot be undone from the entity page. To separate a person that was merged by
mistake, a person with permission to merge entities moves the wrong sightings out with
`POST /entities/{id}/observations/move`, naming each sighting by its programme and handle
and either an existing person or a name for a new one. The programme's links to the
person (mentions, participation in its interviews) move with the sightings, and the two
are recorded as different people, so the next run of that programme resolves to the
right one. Pipelines cannot do this: separating two people is a human decision.
`GET /entities/{id}/observations` lists a person's sightings, and
`GET /entities/{id}/affiliations` lists the organisations they were seen with, most
recent first.

People created before this matching existed are not changed. The first time a programme
mentions one of them again, they are picked up and matched like any other person.

## Story places and characters

A story place is often shot at several real places. A set might stand in for a
house's kitchen, a real street for its front porch, and an aerial plate for the
establishing shot. Built-in types keep the story's side apart from the real
side:

| Type | What it is | What stands in for it |
|---|---|---|
| **Narrative Location** | A place in the story, such as a character's house. | The **Production Location** entities where it was shot. |
| **Character** | A role in the story. | The **Person** entities who play it, or assets such as a puppet. |

A **Production Location** is a production's record of a real place it uses: a
stage, a rented house, a street. It has its own address and map point, and
fields for the location department: **Contact**, **Permits**, **Availability**
and **Access Notes**. It is not a general **Location**. A general location is
a place you track for its own sake. When a production
shoots somewhere you already track as a location, link the production location
to it with **Part Of**: its page then shows that place in its breadcrumb.

One relationship type, **Depicts**, links the real side to the story side.
Add it from the production location's or the person's page: use **Add
Relationship**, choose **Depicts**, then pick the story place or character.

**Link details** (optional) is where you record what the link covered and when:

- **Depiction Scope**: interior, exterior, establishing, aerial or full;
- **Start Date** and **End Date**, as `YYYY`, `YYYY-MM` or `YYYY-MM-DD`;
- a **Description**;
- **Credited As**, the on-screen credit, for a role;
- a **Note**.

You never choose whether the link is a depiction or a portrayal. Media Lake
records it from the two types.

A narrative location's page shows the places that stood in for it in three
ways:

- on a map, under **Depicted by**;
- as cards, under **Shooting locations**;
- as bars, under **How it was depicted, over time**, one bar per place and
  period.

Each place's pin on the map carries a number, and its card carries the same
number in the same coloured ring, so you can match a card to its pin at a
glance. The number appears on a card only while the map is showing that pin: not
before the map has loaded, and not when nearby pins are grouped into one circle
(zoom in to separate them). Hovering a card raises its pin, and its ⌖ button
centres the map on it.

A production location's own page shows what it stood in for (as cards and as
bars over time), the production scenes shot there, the story scenes and shoot
days reached through them, the sets built there and its production details.

A place used twice, years apart, is two links, one for each period. A
character's page lists the people who played it under **Portrayed by**. A person
can no longer be recorded as a fictional or animated character. Create a
**Character** and link the person to it with **Depicts**.

Importing the **OMC Narrative Package** template ([Templates](19-templates.md))
adds:

- scenes and production scenes, objects and wardrobe;
- pipelines that import a screenplay, align it to a cut and import an EDL.

The package's production scenes record which production locations each scene
used, so a story place's depictions fill in on their own. You can still add them
by hand. Its OMC import creates a **Production Location** for each production
location in the file.

## Adding an entity

If you can create entities, **Add** appears top-right on the Entities page.

1. Pick an **Entity Type**. The list is your tenant's live catalog, so a type
   imported a moment ago is already there.
2. Enter a **Name** and, optionally, **Aliases (comma-separated)** — other names
   search should match.
3. For a type that carries a map point (a location), tick **Add a location next**.
   The button becomes **Create and set location**, and after creating you go
   straight to the address and map editor.
4. Save. The new entity appears in the list immediately.

Deleting an entity (from its card's actions, if you have permission) moves it to
Trash. The confirmation says how many days it stays there; see
[Trash and permanent deletion](#trash-and-permanent-deletion).

## Provenance and activity

Every change to an entity is recorded with it: who or what made the change, when,
and what changed. Open **Provenance & activity** in the entity page's header (or
**Activity** in the **⋯** menu). Every entity page has it, including a type with no
designed page. A side panel opens with two tabs, and its title names the entity:

- **Provenance** — who or what made the entity and its metadata. The page itself
  does not say; this tab is where to look. It has up to five parts:
  - **How it was created**: the person who created it, or the pipeline, step and
    run that did, and when. Entities created by hand or imported say *No creation
    provenance was recorded*.
  - **Prompts and models**: each prompt behind the entity, with the step that ran
    it and how many times, then the models. A prompt name opens that prompt's own
    provenance if you may read prompts.
  - **Source**: the artifacts the entity was derived from, if any were recorded.
  - **External IDs**: the ids the entity is known by in other systems, if it has any.
  - **Metadata**: one row per kind of metadata, with its version, who last wrote
    it and when, and the model, prompt and confidence of that version. A pipeline's
    name opens its run if you may open runs.
- **Activity** — every change, newest first. Each row names who made the change,
  with the time beside it, and says what changed on the line below: *Pipeline News
  interview · step materialize_graph*, then *Wrote Interview metadata (version 4)*.
  The changes one pipeline run made are grouped into one row with a count; expand
  it to see them. Changes made by people are never grouped.

The header button opens the tab you used last, and **Provenance** the first time.

Filters narrow the list: **People only** hides changes made by pipelines and agents,
**Kind** picks a kind of change (links, metadata, faces, evidence, details), and
**Date** limits it to the last day, week or month. **Advanced** adds a **Run ID** and a
**Batch ID** box: enter one and choose **Apply** to see only the changes from that
pipeline run or batch (**Clear** removes them). A grouped run line also offers **Filter
to this run**. Each row has **Copy link to this change**; the link opens the page with
the panel open on that row.

A row that changed fields has **Show changes**. It lists each field as *Added*,
*Removed* or *Changed*, with the *Before* and *After* values side by side. If you may
not see the values, it says so instead of showing them.

A row marked *syncing…* has been saved but has not reached the activity list yet; it
settles within a few seconds.

A related entity or asset you are not allowed to see is shown as *a restricted
entity* or *a restricted asset*. The Activity tab needs permission to read entity
activity; without it the tab says so and the rest of the page works as usual.
Activity takes a few seconds to appear after a change.

## Trash and permanent deletion

Deleting an entity does not erase it. It moves to **Trash** for a fixed number of
days (30 unless your administrator changed it). While it is there you can open it,
read-only, with a banner saying when it will be permanently deleted, and restore it.
After that date it is permanently deleted, together with its activity history.

Open **Trash** from the top of the Entities page. It lists deleted entities, soonest
to be permanently deleted first, with who deleted each and when. The search box looks at
the whole of Trash, not only the entries already on screen. Select entries to:

- **Restore** them. They come back exactly as they were, with their links.
- **Delete permanently** (administrators only). For one entity you type its name to
  confirm. This cannot be undone.

**Empty trash** (administrators only) shows how many entities it will delete, then
deletes them all after you confirm. If Trash changes in between, nothing is deleted
and you are asked to try again.

Viewers do not see Trash. Restoring needs the Editor or Administrator role;
deleting permanently needs Administrator.

While an entity is in Trash you cannot remove its faces or evidence. Restore it first,
then remove them. Removing a link or a match exclusion still works in Trash.

A link to an entity that is in Trash reads **In trash** instead of showing it as normal.

An administrator can also **Erase this entity…** from the **⋯** menu of any entity,
in Trash or not. Erasure skips Trash and is permanent; use it when an entity must be
removed now, for example on a privacy request.

To merge two entities, choose **Merge into another entity…** in the **⋯** menu, then pick
the entity that survives. The dialog states which entity is merged into which, that links to
the merged one will resolve to the survivor, and that the merge cannot be undone. It asks for
the ID of the review that approved the merge. Only active entities of the same type are
offered.

An entity that was merged into another opens read-only with **Merged into** and a
link to the entity it was merged into; links to it resolve to that entity.

### Entities and assets in Trash

Assets have a Trash too. They differ where the two kinds of record differ:

| | Entities | Assets |
|---|---|---|
| Time in Trash | set by the deployment (`entities.trash.retention_days`, default 30) | 30 days |
| Permanent deletion | a scheduled job that deletes what is due | the record expires on its date |
| Who can restore | Editor or Administrator (`entities:restore`) | anyone who can edit the asset (`assets:update`) |
| Delete permanently now | Administrator (`entities:purge`) | not offered |
| Empty trash | Administrator | not offered |
| Trash view in the app | **Trash** on the Entities page | none; restore through the API |
| Legal hold | not available | keeps an asset out of permanent deletion |
| Events | `EntityTrashed`, `EntityRestored`, `EntityPurged` | `AssetMovedToTrash`, `AssetRestoredFromTrash`, `AssetPermanentlyDeleted` |

Entity deletion runs as a job because an entity is linked to many other records,
which have to be cleaned up in order. The asset event names are older and are kept
as they are.

## For pipeline and script authors

- **Writing many changes at once.** `POST /entities/batch` takes up to 100
  operations (create, update, metadata, links, primary asset, evidence) and answers
  with one result per operation, in request order. A later operation can refer to an
  entity an earlier one creates. Each operation has an idempotency key; sending the
  same operation again within 24 hours returns the first result without writing
  again, so a retried run does not duplicate its changes. After 24 hours it is a new
  write.
- **Resolving people.** `POST /entities/resolve` takes up to 25 sightings of people in
  one asset and answers, for each, with the person it resolved to and the outcome
  (`matched`, `created`, `review` or `uncorroborated`) and the rule that decided it. The
  `resolve-entities` node calls it; see [How people are matched across
  programmes](#how-people-are-matched-across-programmes).
- **Match exclusions** (a reviewer's decision that two entities are different
  people) can be read by pipelines and Editors, but only content reviews and
  administrators can add or lift one. A pipeline never overrides that decision.
- **Node versions on removed routes.** Some older versions of the entity nodes
  (`build-asset-relationship`, `collect-entities`, `face-suggest`,
  `materialize-entity-graph`) call routes the platform no longer has. They are
  retired: a pipeline pinned to one is refused with `PIPE_036`, which names the
  version to use ([Deploying](08-deploying.md)).

## The schema: fields, blocks, profiles

Open **Schema** in the rail. Its lane has one group, **Author**, with three
pages in the order you build things:

| Page | What it holds |
|---|---|
| **Fields** ([app:/metadata/schema/fields](app:/metadata/schema/fields)) | Reusable, typed definitions — a field is *referenced* by blocks, not owned by one. |
| **Blocks** (`/metadata/schema/blocks`) | A namespaced group of fields on one plane, released as numbered majors. |
| **Profiles** (`/metadata/schema/profiles`) | A set of mounts that pin block majors at paths. |

Every list has a **Search** box, and each row's **Origin** says whether it is
**Platform** (ships with Media Lake) or **Tenant** (yours). The buttons to create
things only appear if you have schema-authoring permission.

### Fields

**New field** asks for a **Display name**, a **Type** (and **Item type** for
lists), an optional **Unit** and **Description**, and the **Capability floor**:
**Editable**, **Searchable**, **Filterable**, **Sortable**. The floor is the most
any use of the field may ever ask of it — a mount can tighten it, never widen it.
A field created without *Searchable* can never become searchable.

A field's **State** is **Unpinned** until a published block major references it.
From then on it is **Frozen**: its type, constraints, unit and capability floor
cannot change. A different meaning needs a new field.

### Blocks and majors

**New block** asks for two things you cannot change later:

- the **Namespace** — lowercase, at least two dot-separated segments
  (`acme.editorial`). It becomes the storage path;
- the **Plane** — **Asset** (one row per asset) or **Segment** (rows that carry a
  time range, for metadata about part of a video or audio file).

Creating a block takes you to its page. A block holds nothing until it has a
**major**: choose **New draft major**, add fields from the catalog, and give each
the **Name in this block** (camelCase — it is the property name and the query
key). Then use the row's actions:

- **Publish** — freezes the major and starts a **Mapping rollout** to every tenant.
  Expand the row to watch it until **All tenants verified**.
- **Deprecate**, then **Archive** — retire an old major in two steps.

### Profiles and mounts

**New profile** takes a **Display name**, an optional **Axis** and **Value** (for
example `mediaType` = `video`) that decide which instances the profile applies
to, and an **Assignment**: **Derived** (computed by the platform, may be
recomputed) or **Asserted** (stated by a caller or pipeline, never silently
overwritten). The axis binding cannot be changed afterwards.

On a profile's page, **Add mount** pins an active major of a block at a **Path**
(defaults to the block's namespace), with a **Cardinality** (**One** or **Many**),
a **Position** for asset-plane blocks (**Whole asset** or **Per representation**),
and **Required at this path**.

Tip: authoring is strictly in lane order. If **Add mount** has nothing to offer,
go back a step — the block needs a published major first.

## When it goes wrong

- **The Entity Types filter says no types are available.** Your tenant has no
  entity types yet. Import one from the template library
  ([Templates](19-templates.md)). In the **Filters** panel, each type is labelled
  **Built-in** (ships with the platform) or **Imported**.
- **An entity you know exists is not in the list.** Check the chips and the
  **Filters** count, then the **Lifecycle** filter: drafts and merged identities
  are hidden by default.
- **An entity's page is read-only, with an "In trash" banner.** It was deleted.
  Use **Restore** on the banner, or ask an Editor to restore it from Trash.
- **"This entity can't be restored because its entity type is no longer
  available."** Its type was removed after it was deleted. Restore or re-import the
  type first.
- **"Trash changed since you looked."** Something was added to or restored from
  Trash while the Empty trash confirmation was open. Nothing was deleted; open it
  again.
- **The Activity tab says activity history isn't available right now.** The history
  service is not answering; the rest of the page still works. Use **Retry** later.
- **A merged entity's page says "Merged into another identity".** Use **View the
  surviving identity**; the old record is kept so links still work.
- **Add Relationship says no relationship types are available.** None is defined
  for this entity type yet; one has to be defined for the type first.
- **Depicts is not offered, or the story place you want is not in its list.**
  **Depicts** only links a real thing to a story one: a production location to a
  narrative location, or a person or an asset to a character. A general
  **Location** depicts nothing: create a **Production Location** for the place the
  production used. The **OMC Narrative Package** adds sets, props and costumes.
  Open the real side's page, not the story's.
- **Link details refuses a date.** Use `YYYY`, `YYYY-MM` or `YYYY-MM-DD` (for
  example `2009-11`). **Create link** stays disabled until the date is valid.
- **Creating a block fails, naming another block.** The platform already owns that
  namespace. The message names the owning block — mount it, or extend it, rather
  than duplicating it.
- **The namespace field rejects your value.** Use at least two lowercase,
  dot-separated segments.
- **You cannot edit a field.** It is **Frozen** — a published major pins it.
- **Add mount says the block has no active major.** Publish a draft first; a draft
  cannot be pinned and an archived major can no longer be resolved.
- **Data written right after publishing is not searchable.** Until a tenant's
  mapping is verified, writes are stored but cannot be queried. Wait for the
  rollout to reach **All tenants verified**.
- **The Blocks plane filter misses blocks.** It narrows only the blocks loaded so
  far; scroll to load more.
- **Removing a mount.** Instances already written are not deleted, but they no
  longer resolve through that mount.

Next: [Content reviews](16-review.md).
