---
part: using
---

# Collections

**You want to:** group assets, segments and entities for a project, a delivery or a team,
fill a group by hand or by rules, nest groups inside each other, and share them.

## What a collection is

A collection is a named group of **items**. An item points at an asset, at a segment (a
time range) of an asset, or at an entity. A collection does not move or copy what it
holds, so one asset can be in many collections, and removing an item never deletes the
asset.

Collections nest. A collection can hold sub-collections, and they can hold their own, down
to 100 levels. The tree on the left of the Collections page shows the nesting. Access
follows it: by default, people who can open a collection can open everything beneath it
(see [Sharing](#sharing-and-access)).

There are no separate manual, smart and hybrid kinds. Any collection can hold items you
added by hand, items that **rules** added, or both. A collection with no rules is one you
fill by hand.

Pipelines, agents and templates can create collections too, not only people.

## Where it is

Click **Collections** in the left rail, or go to [all collections](app:/collections).
The page is titled **Collections**: *Organize your assets into collections*. If
**Collections** is missing from the rail, you do not have permission to view collections;
see [Users, teams and permissions](21-users-teams-permissions.md).

The page has three parts: the **Collections** tree on the left, the bar of controls, and
the collections themselves. Hide the tree with **Hide the collections tree** if you need
the width. It is not shown on narrow screens.

## Finding a collection

- **Search collections**: type part of a name. The count beside the box says how many match. A count ending in + means more load as you scroll.
- **Filters**: narrow by **Collection type** or by **Nesting** (**All collections** or **Top level only**), and tick **Show deleted** to add the deleted collections you may recover to the tree, marked **Deleted** (the cards still show only live collections). The button shows how many filters are active, and **Reset** clears them.
- **Sort**: **Name**, **Date Created** or **Date Modified**, ascending or descending.
- **Fields** and **Appearance**: which details each card shows, and grid, list or table view. These preferences are shared with the [Assets](12-assets.md) page.

## The tree

The tree loads one level at a time. Open a row with its arrow, and click **Show more** at
the end of a long level. Click a row to open that collection. Each row's actions menu (or
a right click) offers **Rename**, **New sub-collection**, **Move**, **Delete** and, for a
deleted collection, **Recover**. A collection cannot be recovered while one above it is still deleted; recover
that one first.

- **New sub-collection** adds a row in place. Type its name.
- **Drag a row onto another** to move it. Nothing moves yet: a confirmation lists the people, teams and, if it applies, everyone in the organisation who would **Gain access** or **Lose access** by the move, and only **Move** carries it out. A collection cannot be moved into itself or into one of its own sub-collections.
- A collection with no owner shows the marker *No owner: an administrator needs to reassign it* (see [Orphaned collections](#orphaned-collections-for-administrators)).

## Creating a collection

1. Click **Create** at the top right of the page. You only see it if you are allowed to create collections.
2. Enter a **Collection Name** and, optionally, a **Description**.
3. If your workspace defines more than one, pick a **Collection Type**. The type is fixed once the collection exists.
4. Click **Create**. You will see *Collection created successfully*.

To create one inside another, open the parent and click **New sub-collection**, or use the
tree. A collection whose type has a metadata schema shows a **Type metadata** form with the
fields that schema defines. Cover images are chosen after the collection is saved (see
[Cover images](#cover-images)).

## Adding items

- From an asset card on the Assets or search pages: **Add to collection**, then pick the collection. You can create a new collection from the same picker.
- From a moment card in search results (a transcript line, a shot): **Add to collection** adds just that moment, its time range on its asset, not the whole asset. If it is already in the collection you will see *Already in this collection*.
- For many assets: select them (Cmd/Ctrl-click or Shift-click) so they land in the asset bin, then use **Add to collection** in the bin.
- Drag assets from the asset bin, or items from another collection's grid, into the collection's grid.
- Rules add items for you (see [Rules](#rules)).

A collection's type can limit what it accepts: which kinds of item (assets, segments,
entities), which media types, or no duplicate assets. An item that breaks a limit is
refused with a message.

## Inside a collection

Click a collection card or a tree row to open it. The page shows a breadcrumb back to
**All Collections**, the name, the **Cover images**, **Your access** (and, if it comes from a parent, *inherited from* that collection), the **Contents**
(item count, sub-collection count and the count including sub-collections, with an
*as of* time), and how many people and teams it is shared with. Below are the rules, the
**Sub-collections**, and **In this collection**.

### Items

Items load a page at a time. Each tile opens what it holds: an asset opens its page, a
segment shows its time range and opens the asset at that point, an entity opens the entity.
A tile can also say:

| Tile | Meaning |
|---|---|
| **Added by a rule** | A rule included it, not a person. |
| **In trash** | The asset is in the trash. It is still listed, so you know. |
| **You do not have access to this item** | The item exists but you may not open it. |
| **This item no longer exists** | It was purged. Remove it from the collection. |

Above the items, **Search this collection** searches inside the collection, and **Sort by**
offers **Collection order** and the sort fields of search. Reordering and removing need the
collection order. In collection order, drag a tile to reorder it, or press Alt and an arrow
key. Select tiles to open the bulk bar: **Add to another collection**, **Remove from
collection** and **Clear the selection**.

The buttons at the top right depend on your access:

- **Pin** / **Unpin** (the star): keep it among your favourites. Favourites are yours alone.
- **New sub-collection**, **Edit**, **Smart Rules** and **Move**: for people who can edit it.
- **Share**: for people with admin access.
- **Delete**: for the owner, the owning team's admins and tenant administrators.

**Edit** changes the name, description, **Type metadata** and the cover images.

### Removing items, and "Removed by you"

Use the trash icon on a tile (**Remove from collection**), or the bulk bar. Removing an
item that you added by hand takes it out. Removing an item that a rule added keeps it out:
the rule will not add it back. The **Removed by you** panel lists those items. A rule
still matches them, and **Restore** lets the rule bring one back.

## Rules

A rule fills a collection automatically with the assets or entities that match a set of
conditions, now and as new ones arrive. Open the collection and click **Smart Rules**.
A collection holds up to 20 rules.

1. Click **New rule**. Give it a **Rule name** (for example *Approved videos*).
2. Choose what it **Applies to**: **Assets** or **Entities**.
3. Build the conditions. Each condition is a **Field**, a **Condition** (**is any of**, **is between**, **has a value**) and a **Value**. Use **Pick values from your library** to choose from values that exist. **Add group** nests a group that matches **all of** or **any of** its conditions, and **Exclude** turns a condition or group into a *not*. A rule has at most 20 conditions and 5 levels of groups.
4. Or click **Start from current search** to turn your current search filters into conditions. The editor lists the parts of the search that cannot be a rule condition, such as search text or semantic search.
5. Watch the line *N items match right now*. It counts as you edit.
6. Click **Create rule**.

Each rule shows its state:

| State | Meaning |
|---|---|
| **Waiting to start** | Saved, not started. |
| **Syncing** | The first pass over what already exists is running. The row shows how many items were processed. |
| **Up to date** | The first pass is done, and new matches are added as they appear. The row shows when it last synced and how many it matched. |
| **Failed** | The sync stopped. The row says why. Click **Retry**. |
| **Being deleted** | The rule is being removed. |

**Sync now** runs the first pass again. Editing a rule syncs it again.

**Deleting a rule** asks what happens to the items it added: **Keep them** (they stay as
items you added by hand) or **Remove them** (they leave, unless you added them by hand or
another rule includes them).

If your organisation has reached its limit of rules, the editor says so; delete one
elsewhere first.

## Sharing and access

Click **Share** on the collection page. You need admin access on the collection.

- **Share with**: choose **User** or **Team**, find them, choose a level and optionally **Access expires**, then **Share**.
- **Everyone in this tenant**: one row that gives every signed-in person in your organisation access, up to **Editor**. If your organisation turned this off, the row is disabled and says so; a grant made earlier has no effect while it is off.
- **Who has access** lists direct grants, which you can change or remove, and grants **Inherited from** a parent collection, which are read-only here and link to the collection they come from.
- **Inherit access from the parent collection**: on by default. Turn it off to share a collection only with the people listed on it. A child can add access above what it inherits; it can never lower it.

| Level | Can |
|---|---|
| **Viewer** | View the collection and its items. |
| **Contributor** | Add and remove items. |
| **Editor** | Also edit the collection's details, and manage rules. |
| **Admin** | Also manage who has access. |
| **Owner** | Also delete the collection and transfer it. |

You cannot grant a level above your own. A collection holds at most 100 grants. Sharing
never makes someone the owner, and no sharing level deletes or transfers the collection.

**Ownership.** Every collection has one owner, a person or a team. **Transfer ownership**
hands it to someone else, and your own access ends unless you share it with yourself. The
owner, the owning team's admins and tenant administrators can transfer it. To give a
collection to a team you must be a member of that team.

Moving a collection changes who can open it, because access follows the tree. That is why
a move asks first.

## Cover images

Open **Edit** on a saved collection to set **Cover art**. There are three slots, **Poster**,
**Banner** and **Square**, and each can come from **an asset**, **an uploaded image** or
**automatic**, which uses the first items. Uploaded images are JPEG, PNG, WebP or AVIF, up
to 2 MiB and between 200 and 4096 pixels on each side, with an optional credit line.
**Reset to automatic** goes back.

## Deleting and recovering

**Delete** asks you to confirm by name. Only the collection you delete is marked deleted.
Everything beneath it is deleted with it and comes back when you recover it. The collection
is recoverable for 30 days, then it and everything beneath it is removed for good. The
items it held are never deleted. (The dialog's first line says the action cannot be undone;
recovery still works.)

To recover, open the deleted collection (tick **Show deleted** in **Filters**) and click
**Recover**.

## Types and actions

A **collection type** is a template for collections: a name, an icon and colour, the item
kinds and media types it accepts, an optional **Metadata schema** (a Schema block and its
version), and **Actions**. People who may list types see the types page at
`/collections/types`: click **Collections** in the left rail, then **Types** under
**Manage** in the lane that opens beside it. The lane only appears when you can see more
than the collections list.

- **New type** creates one. System types are read-only. A type that collections still use cannot be deleted.
- **Metadata schema** binds a Schema block of scope *collection* (see [Entities and schema](15-entities-and-schema.md)). The **Type metadata** form of a collection follows it. When the type moves to a newer version, **Edit** offers **Upgrade to version N**, which checks the collection's metadata against it.
- **Actions** are buttons for the **Toolbar**, the **Item menu** and the **Bulk bar**, up to 10 in each. An action runs a pipeline on the collection or on the selected items, or opens a page in the app. It needs a capability you hold, and it runs as you.

Note: the action buttons a type configures are not shown on the collection page yet. The
types page defines them.

## Orphaned collections (for administrators)

When the owner or owning team of a collection is deleted, nobody owns it and only a tenant
administrator can manage it. Administrators see **Orphaned** under **Manage** in the
Collections lane. Each row has
**Reassign**: choose a user or team to become the owner.

## Tips

- Use a rule for anything you would otherwise keep up to date by hand, such as "everything tagged for this campaign".
- Collections are a good input for pipelines: put the assets in a collection, open them in the bin, and run a pipeline on all of them. See [Running and watching](09-running.md).
- Put a project's collections under one parent and share the parent. Everything beneath it follows.

## When it goes wrong

- **"No collections found."** None exist yet, or none you can see. Create one, or ask someone to share theirs.
- **"No collections match your search."** The search or filters exclude everything. Clear the search box and click **Reset** in Filters.
- **"This collection could not be found, or you do not have access to it."** It was purged, the link is wrong, or it is not shared with you. Use **Back to all collections**.
- **There is no Create button.** You are not allowed to create collections.
- **Edit, Smart Rules, Share or Delete is missing on a collection.** Your access to that collection does not include it. A **Viewer** sees none of them. Ask its owner or an **Admin** of it.
- **"Nothing in this collection yet. Add assets from the Assets page."** A collection with no items and no rules.
- **"Nothing matches yet. Check the rules, or run an evaluation."** A collection whose rules match nothing yet. Check each rule's state and the count in the editor.
- **A rule is **Failed**.** Read the reason on the row and click **Retry**.
- **A rule keeps not adding an item.** You removed that item by hand, which keeps it out. Find it in **Removed by you** and click **Restore**.
- **A collection I could open is gone from my list.** Someone moved it under a collection you cannot open, or turned off inheritance. Ask its owner.
- **"Could not move the collection."** A collection cannot be moved into itself or into one of its own sub-collections; pick a different parent.
- **"Sharing with everyone is turned off for your organisation."** A tenant administrator controls it.
- **"You must be a member of that team to give it this collection."** Join the team, or give the collection to a person.
- **"Could not load people and teams. You may not have permission to share this collection."** Managing access needs **Admin** on the collection, or ownership of it.
- **"Someone changed this collection. Close the dialog and open it again."** Another person saved at the same moment.
