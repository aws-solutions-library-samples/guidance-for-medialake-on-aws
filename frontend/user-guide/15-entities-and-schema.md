---
part: using
---

# Entities and schema

**You want to:** find the people, organizations and places your media is about,
add or correct one by hand, and understand the schema that decides what metadata
an asset can carry.

One rail item covers this chapter: **Metadata**. Clicking it opens a lane with
**Entities**, and under **Schema**, the schema pages. Entities and Schema each have
their own permission, so you may see one without the other. If you can only see
entities, the rail item is named **Entities** and there is no lane. If you see
neither, you have no access to them; ask your tenant administrator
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

Open **Metadata** in the rail, then **Entities** (the address is `/metadata/entities`).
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
  relationship type and a target (**Link to another entity**). Once a target is chosen,
  the link's own fields (a role, a note, a period) appear under **Link details**. A link
  can only carry the fields its relationship type defines; if the service refuses a
  value, the message names the field and what it accepts;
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

### Columns and widths

A page's content is laid out in **regions**: each group is one, and a view with no
groups has one for the whole page. Every region has a **Columns** setting with five
choices, each drawn as a small picture of its columns:

- **One**: a single column, every section full width.
- **Two** (the default): two equal columns.
- **Three**: three equal columns.
- **Wide left** and **Wide right**: two columns, 2:1 or 1:2.

Set it on the group (select the group in the view builder) or, for a view without
groups, on the view itself under **Page columns**. In a view with a poster rail, the
content beside the rail is one full-width column until you set **Columns** or give a
section a column or width; after that it is laid out like any other region.

Each section then has a **Column** (A, B or C, only as many as the layout has) and a
**Width** (one column up to the number of columns the layout has). A full-width section
breaks the columns into rows: the sections above it finish first, then it spans the page,
then the columns start again. In a three-column layout a two-column-wide section sits at
its own column (A spans columns 1-2, B spans columns 2-3) and the one column left free
beside it takes the sections that follow in that column, until the next wide section.
A free column with nothing visible in it gives its space to the wide section. On a narrow
screen every layout is one column, in the order the sections are authored.

On the builder canvas each region is drawn as its columns. Drag a section into the column
you want, or between two sections of a column; **move up** and **move down** step through
a column.

Changing a region's layout never removes or rewrites a section. A section placed in a
column the layout does not have is drawn in the last column it does, and a width wider than
the layout is drawn as wide as it can be; the builder shows a warning (not an error) so
you know, and switching back restores the layout you designed. A page designed before
these settings existed looks exactly as it did.

### Empty fields, columns and sections

A designed page hides what has nothing to show. Two settings control it, per
section and for the whole page:

- **Hide empty fields** (on by default). A metadata field with no value is not
  drawn, and a table column is dropped when none of the rows loaded so far has a
  value in it (a relationship table's columns, a relationship list's link fields, and
  the **Role**, **At** and **Linked** columns of an asset table). The columns return when a
  later page of rows brings a value. A field you may edit inline stays visible
  even when empty, so you can fill it in. `0` and `false` count as values.
- **Hide section when empty** (off by default). A section with no rows, or with
  no field left to draw, disappears completely: no card, no heading and no
  jump-bar chip. A group whose sections are all hidden loses its chip as well.
  A section whose data failed to load stays, with its retry. This applies to
  metadata tables, field groups, facts strips, relationship tables and lists,
  segment bars, and asset galleries and tables. In the view builder's preview the section is always drawn,
  so you can still select it.

In the view builder, select a section and set each of the two to **Page default**,
**On** or **Off** in **Empty fields and sections**. Select the view itself, outside any
section, to change the page defaults under **Empty-state defaults**. A section's own
setting wins over the page default.

A **Metadata table** shows every field of its namespace unless you choose some under
**Fields shown**. It then draws only those fields, in the order you picked them, and
none of them waits behind the **＋ N more fields** pill. Leave the list empty to show all
of them: the block's display settings then decide which fields are drawn, in what
order, and which wait behind the pill (see **Which fields a card shows, and in what
order** under the schema section below).

### Columns of a relationship table

A relationship table shows the linked entity's name, then the columns you list, in your
order. In the view builder, select the table and use **Columns**:

- **Add a column** offers the type of the linked item, each field of the linked item,
  each field of the link, and who linked it. Picking one adds a finished column.
- **Add length column** takes a start field and an end field and shows the time between
  them.
- Each column has a **Header** you can type, arrows to move it, and a remove button.
- A column on a field of the linked item can list several fields. The cell shows the
  first one that has a value. That lets one **Start** column serve a table that mixes
  kinds, for example an interview's start time and a story's start date.

The table shows nothing you did not list. Who made a link, and when, is a column you add
(**Who linked it, and when**); it is not there by default.

With **Hide empty fields** on, a column no loaded row fills is left out, and so is the
type column while every row is the same kind. A start time inside an interview plays the
programme from that point. An empty cell is a dash that reads "Not recorded".

On a narrow screen, or in a narrow column, the table does not scroll sideways. Each row
becomes the name, then each value that is not empty with its column header in front.

A section you gave no heading takes a default one: a relationship list its relationship's
name, a section showing one field that field's name, any other fields section
**Details**, and a graph **Related entities**.

### Widgets you can put on a page

In the view builder, the **Sections** pane on the left lists every widget, grouped
under **Details**, **Media**, **Relationships**, **Time & place** and **Other**. Each
row shows a small sketch of the widget and one line saying what it is. Drag a row onto
the page, or select it to add it at the end. A new widget starts in its "not bound
yet" state until you choose what it shows.

Details
- **Metadata**: every field of one metadata namespace, with its version history.
- **Field group**: a hand-picked list of fields, in the order you choose.
- **Facts strip**: one compact row of up to six key facts, each a small label over a
  value (for example founded, headquarters and type on an organization). A fact with
  no value is left out, and the strip cannot be edited in place.

Media
- **Assets**: related assets as a grid of thumbnails, with type filters.
- **Asset table**: the same assets as a table, one row per asset.

Relationships
- **Relationships**: linked entities as rows, cards, tiles or chips. **Tiles** is a
  dense grid of small thumbnails, each with a name and one line of detail, for long
  lists.
- **Relationship table**: linked entities in a table whose columns you choose (see
  **Columns of a relationship table** below).
- **Hierarchy cards**: the chain of parents above this entity.
- **Sequence strip**: the previous and next entity in a sequence.
- **Entity graph**: the network of linked entities, as a table or a graph.

Time & place
- **Timeline**: dates, or the dated links of a relationship, on a timeline.
- **Segment bar**: when each linked entity appears, as segments on one time bar. Each
  linked entity gets its own track, and the bar runs from the earliest start to the
  latest end among the links shown. Choose which link fields hold the start and end
  (they default to `startTime` and `endTime`, which participant links carry). A link
  with no usable range is listed under the bar. On an interview page, selecting a
  segment opens the programme at that range.
- **Map**: located entities pinned on a map.

Other
- **Graph launcher**: a button that opens the entity graph in a dialog.
- **Help block**: a block of guidance text you write yourself.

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
designed page. A side panel opens with two tabs (three for a person or another
identity), and its title names the entity:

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
- **Identity** — shown only for a person, or another entity that is an identity. It
  holds what the system keeps to recognise them: where they appear, their stored
  faces and voice, and the evidence that identifies them. These no longer sit on the
  page itself. A single **Identity evidence** row on the page opens the panel on this
  tab. Nothing in the tab is loaded until you open it.

The header button opens the tab you used last, and **Provenance** the first time. If
you last used **Identity** and open an entity that has no such tab, it opens on
**Provenance**.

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

## The schema: fields and blocks

Open **Metadata** in the rail. Under **Schema** its lane has two pages, in the
order you build things:

| Page | What it holds |
|---|---|
| **Fields** ([app:/metadata/schema/fields](app:/metadata/schema/fields)) | Reusable, typed definitions. A field is *referenced* by blocks, not owned by one. |
| **Blocks** ([app:/metadata/schema/blocks](app:/metadata/schema/blocks)) | A namespaced group of fields, for one kind of thing, released as versions. |

Every list has a **Search** box, and each row's **Origin** says whether it is
**Platform** (ships with Media Lake) or **Tenant** (yours). What you can do depends on
your role:

| Role | Can |
|---|---|
| Viewer | Read fields, blocks, versions, settings and index state. |
| Editor | Also create, edit, publish, deprecate and archive. |
| Administrator | Also delete things never published, and change a block's write mode and versioning. |
| Platform administrator | Also change platform blocks and fields. Everyone else can only copy them. |

Buttons you cannot use are hidden, or shown disabled with the reason.

### Fields

**New field** asks for a **Display name**, a **Type** (and **Item type** for lists), an
optional **Unit** and **Description**, and the **Capability floor**: **Editable**,
**Searchable**, **Filterable**, **Sortable**. The type is fixed: a different type needs a
new field. Two types hold free-form data: an **openMap** keeps any keys and is searched as
one blob of words; an **object** is stored as written and not searched.

Click a field to open it. You see which published versions use it, and you can change its
display name and description. An administrator can delete a field that no published
version uses; once a version uses it, leave it out of the next version instead.

### Blocks

**New block** first asks for a **Scope**, what the block describes:

| Scope | Describes | Applies to |
|---|---|---|
| **Asset** | A whole asset, or (on the **Segment** plane) spans of its timeline | Media types |
| **Per-file** | One file of an asset, such as the master or a proxy | Media types and file purposes (`master/video`) |
| **Entity** | An entity type, such as a person | Leave empty to define a new type, or name existing types to add fields to them |
| **Relationship** | A typed link between entities | Nothing |
| **Collection** | Metadata a collection type binds | Nothing |

A segment block can be a **Variant of** another segment block: the same kind of segments
made by another method. The **Namespace** is the block's identity and never changes. An
entity or relationship block that defines a type uses `entity.` or `relationship.` and one
lower-case name (`entity.production-location`); an entity block that extends other types
uses two names (`acme.credits`). "Applies to" decides where a block is shown; it never
blocks a write.

A block's page has four tabs.

**Fields and draft.** A block has one draft. **Start a draft** copies the live version;
add and remove fields, give each a name in this block (camelCase), mark it required or
optional, and for an enum list the values this block allows. A per-file block can name the
**Source tag** each field is read from; entity and collection blocks have a **Key rule**;
segment blocks have **Granularity**; relationship blocks have **Relationship rules**
(source and target types, cardinality, reverse label, allowed pairings). **Save draft**,
then **Publish**: Media Lake compares the draft with the live version, shows whether it is
a **major**, **minor** or **patch** change, lists each change and what depends on the
block, and publishes when you confirm. Removing a field, making one required or closing
the block is a major; adding an optional field or opening the block is a minor; a source
tag is a patch. **Drop draft** discards it.

**Which fields a card shows, and in what order.** Every field of a block is in one of
three states: **Card** (a row on the card), **Under more** (behind the card's
**＋ N more fields** pill) or **Hidden** (not drawn on a detail card at all). Below the
count line (for example `7 shown · 3 under more · 2 hidden`) the field rows are drawn in
three groups, in the order a metadata card draws them: **Shown on cards**, **Under more**
and **Hidden**. Each row has a three-way pick. Change it and the row moves to the end of
its new group. A field with no choice yet is on the card, after the ones that have a
place. Drag a row by its grip to reorder it inside **Shown on cards** or **Under more**;
a hidden row has no grip. With the keyboard, focus the grip, press Space to lift the
row, the arrow keys to move it, Space to drop it, and Escape to cancel; a screen reader
says where the row is. A row cannot be dragged into another group: the pick is the one
way to change its state. If you hide a required field, the screen warns that no one can
fill it from a card.

**Hidden is not security.** It only decides what a card draws. A hidden field is still
stored, returned by the API, found by search, exported, editable through the API and
shown in a version's history and in a comparison. Use permissions to control who can
read or change a value.

These settings belong to the block, not to a version. They save the moment you change
them, with no draft and no publish, and they never change the block's version number.
A field you add to the draft has no pick or grip until you save the draft, and once
published it appears last among the shown rows until you move it. The settings apply to
the metadata card on an asset's page, to the metadata tables on an entity's page and to
the details of a segment row; lists, grid cards and search results are not affected. An
entity type's own block also decides the entity page's card of its own details (the one
a page with no designed layout calls **Other details**): a field that block puts under
more waits behind the pill there, and a hidden one is not drawn. A value that block does
not name stays shown on that card. A card whose fields a page designer picked by hand
always shows all of them.

**Keys the block does not name.** An open block accepts keys it has no field for. Its
**Settings** tab has an **Unnamed keys** pick: **Under more** (the default) puts those
keys behind the pill, after the named ones; **Hidden** leaves them off the card. It saves
at once, and it is shown only for an open block.

**What a field is for (its job).** Each saved field row has a **Job** pick beside its
display pick. A job says what the field is for on a screen. It lists only the jobs that
fit this block and this field's type, and a field has at most one job. A job is held by
at most one field: pick a job another field holds and it moves, and the other row's job
clears in the same save. The jobs are **Title** (the title of a record or a timeline
row), **Subtitle**, **Thumbnail** and **Map point** (entity and collection blocks),
and, on a segment block, **Title**, **Confidence** (the confidence chip),
**Colour key** (the entity a row is about), **Paragraph** (a full-width paragraph under
the title), **Progress** (a value of `live` shows an **In progress** chip), **Row kind**
(a value of `ad_break` shows the row as an ad break), **Part number** and **Part ranges**
(together, the **Part n of m** chip). A field that holds a job is drawn by that job and is
not repeated in the row's details. With no title, a row uses its first shown text
field. A job on a hidden field is still drawn by its job. Like the display pick, a job
saves at once, takes no draft and does not change the version. A reader sees the job as
text and no pick.

**What a number measures (its unit).** **New field** offers a **Unit** for a number or
integer field, picked from a fixed list: bytes, bits per second, kilobits per second, hertz,
frames per second, seconds, milliseconds, pixels, LUFS or plain number. A screen reads
a value by its unit: a bytes field reads `583.65 MB`, a bits per second field `8 Mbps`, and a
plain number is digits with no grouping, whatever the field is called. A field with no
unit reads as a grouped number, and a text field is always shown as written. Once a
published version uses the field, its unit can no longer change and the field's detail
shows it as read-only text.

**Names in other languages.** A field's detail and **New field** have a **Display name**
row for each language besides English. People who use that language see it as the field's
label on rows and cards, and everyone else sees the default display name. The detail of
an **enum** field also has **Names of the values**: one row per value of that field and per
language, English included. A value is shown by its name in the reader's language, then in
English, then as stored.

You need permission to edit blocks. On a platform block only a platform administrator
can change them: everyone else sees the picks and grips disabled, with the reason, and a
viewer sees no grips. If someone else changed the block first, the screen reloads and
tells you, and you make your change again.

**Versions.** One row per major with its live version; expand a row to see older versions
of that major. **Deprecate** a major to stop new use while its data still resolves, then
**Archive** it. Archive shows what depends on the major; archiving the last live major
asks you to type the namespace, because nothing resolves afterwards.

**Settings.** Changed in place, without a new version: **Open** (through the draft;
closing is a major), **Index loose keys** (open blocks only), **Applies to**, **Index
flags** per field (they only turn on), **Write mode** and **Keep versions of written
values** (administrators), the promotion rules, and for entity and collection blocks the
**Display** labels. If someone else saved first, the settings reload and you make your
change again.

**Index.** Which fields are in the search index mapping, the state of your tenant's index,
and how much of the field budget your blocks use. A publish past the budget is refused.
Each indexed field shows its own state: **Applied** (it is in the index and older data has
been filled in), **Being applied** (the mapping or the fill of older data is still running;
the tab refreshes by itself until it settles), or **Failed** with the reason (the index
refused the field, or filling in older data failed twice in a row). You need permission to
read search to see these states.

**Copy** creates a block at a new namespace from this one's latest version. Copying your
own block replaces it: the old one is deprecated and points at the copy. Copying a platform
block makes your own fork and leaves the platform block as it is. Pipelines and grants that
name the old namespace are not changed. An administrator can **Delete** a block that was
never published.

A collection type bound to a block links to it from **Collections → Types**.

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
- **Creating a block fails, naming another block.** That namespace is taken. Copy or
  extend the existing block rather than duplicating it.
- **The namespace field rejects your value.** The rule depends on the scope: see
  [Blocks](#blocks). The message under the field says which rule applies.
- **Publish says nothing changed, or the change is not allowed.** The draft is the same
  as the live version, or it changes a field's type. A different type needs a new field.
- **An index flag cannot be turned off.** Flags only turn on, because an index mapping
  only grows. Leave the field out of a new major or use a new field name.
- **Data written right after publishing is not searchable.** The tenant index takes the
  new mapping shortly after publishing. The block's **Index** tab shows when it is
  **Up to date**, and each field reads **Applied** once it can be searched.
- **A field stays Failed on the Index tab.** Read the reason beside it. A field the index
  refused (for example past the index's field limit) needs a platform administrator; a fill
  of older data that failed is tried again on the next index sweep, and the field turns
  **Applied** when it finishes.
- **Settings say someone else changed them.** They were reloaded; make your change again.

Next: [Content reviews](16-review.md).
