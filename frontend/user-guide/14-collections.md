---
part: using
---

# Collections

**You want to:** group assets for a project, a delivery or a team, keep that group up
to date by hand or by rules, nest groups inside each other, and share them.

## What a collection is

A collection is a named list of assets. It points at assets; it does not move or copy
them, so one asset can be in many collections and removing it from a collection never
deletes it. Collections can contain **sub-collections**, up to ten levels deep.

Every collection has a membership type, chosen when you create it and fixed after
that:

| Membership | How assets get in |
|---|---|
| **Manual Collection** | You choose exactly which assets belong. |
| **Smart Collection** | Rules keep this collection in sync automatically. |
| **Hybrid Collection** | Rules add assets, and you can also add or remove them by hand. |

Collections can also be created by pipelines, agents and templates, not only by
people — the **Created by** filter below tells them apart.

## Where it is

Click **Collections** in the left rail, or go to
[all collections](app:/collections/all). The page is titled **Collections** —
*Organize your assets into collections*. If **Collections** is missing from the rail,
you do not have permission to view collections; see
[Users, teams and permissions](21-users-teams-permissions.md).

The page has three parts: a **Collections** tree on the left that shows the nesting,
the bar of controls, and the collections themselves. Hide the tree with its
**Hide the collections tree** button if you need the width; it is not shown on narrow
screens.

## Finding a collection

- **Search collections** — type part of a name. The count beside the box says how many match; a count ending in + means more are still to load as you scroll.
- **Filters** — narrow by **Collection type**, by **Created by** (**A person**, **A pipeline**, **An agent**, **A template**), or by **Nesting** (**All collections** or **Top level only**). The button shows how many filters are active; **Reset** clears them.
- **Sort** — **Name**, **Date Created**, **Date Modified** or **Asset count**.
- **Fields** and **Appearance** — which details each card shows, and grid, list or table view. These are your preferences, shared with the [Assets](12-assets.md) page.

## Creating a collection

1. Click **Create** at the top right of the page (or the **+** in the tree header). You only see it if you are allowed to create collections.
2. Enter a **Collection Name** and, optionally, a **Description**.
3. Under **How membership works**, choose **Manual Collection**, **Smart Collection** or **Hybrid Collection**. This cannot be changed later.
4. If your workspace defines more than one, pick a **Collection Type**. This is also fixed once created.
5. Optionally pick an **Accent colour**.
6. Click **Create**. You will see *Collection created successfully*.

To create one inside another, open the parent and click **New sub-collection**, or use
**New sub-collection** in the tree row's actions menu.

## Adding assets

- From an asset card on the Assets or search pages: **Add to collection**, then pick the collection. You can create a new collection from the same picker.
- From a moment card in search results (a transcript line, a shot): **Add to collection** adds just that moment — its time range on its asset — not the whole asset. If the moment is already in the collection you will see *Already in this collection*.
- For many assets: select them (Cmd/Ctrl-click or Shift-click) so they land in the asset bin, then use **Add to collection** in the bin.
- For smart and hybrid collections, rules add assets for you (below).

## Inside a collection

Click a collection card or a tree row to open it. The page shows a breadcrumb back to
**All Collections**, the name with its membership badge, the asset and sub-collection
counts, and who it is shared with. Below that are any **Sub-collections**, then
**In this collection**.

Each tile opens what it holds. An asset opens its page. A moment shows its time range
on the tile (for example `00:00:07.340 → 00:00:10.449`), its length, the lane it came
from, and the frame at its in point; clicking it opens the asset at the moment, with the
player at the in point and the moment highlighted on the timeline.

The buttons at the top right depend on your access to this collection:

- **Pin** / **Unpin** (the star) — keep it among your favourites.
- **New sub-collection** and **Edit** — edit the name, description, accent colour, cover art (an image from an asset in the collection), **Tags** and **Custom metadata**.
- **Smart Rules** — for smart and hybrid collections (below).
- **Share** — give people or teams access (below).
- **Delete**.

To take an asset out, use the trash icon on its tile (**Remove from collection**).
Removing an asset that a rule added keeps it out — the rule will not add it back.

## Rules for smart and hybrid collections

Open the collection and click **Smart Rules**. To add a rule:

1. Give it a **Rule name** (for example *All videos*).
2. Choose a **Field**, a **Condition** — **is**, **is not**, **contains**, **is any of**, **is none of**, **is greater than**, **is at least**, **is less than**, **is at most**, **exists** — and a **Value**. For "is any of" and "is none of", separate values with commas.
3. Click **Preview Matching Assets** to see how many assets it would match before you commit.
4. Click **Add Rule**.

The collection page lists each rule with its match count. **Evaluate now** re-checks
the rules immediately and reports how many assets were added and removed. Removing a
rule keeps the assets it already added. A manual collection has no rules; the dialog
says so.

## Sharing

Click **Share** on the collection page, or **Share** on its card.

1. Under **Share with**, choose **User** or **Team**, then find the person or team.
2. Choose a permission: **Viewer** (view the collection and its assets), **Contributor** (add and remove assets), **Editor** (also edit collection details) or **Admin** (also manage who has access).
3. Optionally set **Access expires**.
4. Click **Share**.

**Who has access** lists everyone it is shared with; **Remove access** takes it away.
No sharing level lets someone delete the collection or transfer its ownership.

## Moving, editing and deleting from the list

A collection card carries **Add to favorites**, **Edit**, **Move**, **Rules**, **Share**
and **Delete**, each shown only when you are allowed to use it. **Move** asks for a
**New parent** or **Top level (no parent)**; a collection cannot be moved into itself
or into one of its own sub-collections. In the tree, each row's actions menu offers
**Rename**, **New sub-collection** and **Delete**.

**Delete** asks you to confirm by name. The collection is recoverable for 30 days
before it is permanently removed, and the assets in it are never deleted. If it has
sub-collections, you must also tick **Also delete** them.

## Tips

- Use a smart collection for anything you would otherwise keep up to date by hand, such as "everything tagged for this campaign".
- Collections are a good input for pipelines: put the assets in a collection, open them in the bin, and run a pipeline on all of them. See [Running and watching](09-running.md).
- The **Types** entry under Collections in the rail is not built yet; it shows *Coming Soon*.

## When it goes wrong

- **"No collections found."** None exist yet, or none you can see. Create one, or ask someone to share theirs.
- **"No collections match your search."** The search or filters exclude everything. Clear the search box and click **Reset** in Filters.
- **"This collection could not be found, or you do not have access to it."** It was deleted, the link is wrong, or it is not shared with you. Use **Back to all collections**.
- **There is no Create button.** You are not allowed to create collections.
- **Edit, Smart Rules, Share or Delete is missing on a collection.** Your access to that collection does not include it — for example, a **Viewer** sees none of them. Ask its owner or an **Admin** of it.
- **"Nothing in this collection yet. Add assets from the Assets page."** A manual collection with no assets — add some.
- **"Nothing matches yet. Check the rules, or run an evaluation."** A smart collection whose rules match nothing yet. Check the rules with **Preview Matching Assets**, then **Evaluate now**.
- **"The rule could not be checked right now, so no match count is available. Nothing was changed."** Evaluation did not run; try **Evaluate now** again later.
- **A tile says "This asset is no longer available".** The asset was deleted or you can no longer see it. Remove it from the collection.
- **"Could not load people and teams. You may not have permission to share this collection."** Managing access needs **Admin** on the collection, or ownership of it.
- **A rule keeps not adding an asset.** Someone removed that asset from the collection by hand, which keeps it out. Add it back by hand if the collection is hybrid.
- **"Could not move the collection."** A collection cannot be moved into itself or into one of its own sub-collections; pick a different **New parent**.
