---
type: Concept
title: Glossary
description: The canonical vocabulary of Media Lake. One term per concept, with the words to avoid.
  Read before naming anything user-facing or writing a spec; the domain concepts hold the mechanics.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
---
# Media Lake

Media Lake is a media asset management platform: it catalogs media that lives in customers' own
storage, derives proxies and metadata from it, and runs pipelines over it. This glossary fixes the
words the product, the code and the documentation use for its concepts. It defines what a thing
*is*; how it works lives in `domains/` and `concepts/` (storage placement, for instance, in
[assets storage tiering](domains/assets/storage.md)).

## Language

### Storage placement

**Storage Tier**:
Where a **Representation**'s bytes sit on the cost/readability scale, as a user sees it: **Online**,
**Nearline** or **Offline**. Derived from the **Storage Class**; never stored itself.
_Avoid_: tier (unqualified), hot/cold/archive, level

**Online**:
The **Storage Tier** whose bytes are **Readable** at full price (for example S3 `STANDARD`).
_Avoid_: hot, active (a lifecycle state), standard (a storage class)

**Nearline**:
The **Storage Tier** whose bytes are still **Readable** with a plain read but stored in a cheaper
class with minimum-duration or access charges (for example `GLACIER_IR`, `STANDARD_IA`).
_Avoid_: cold (the analytics tier of the same name), cool, infrequent

**Offline**:
The **Storage Tier** whose bytes need a **Retrieval** before they can be read (for example
`DEEP_ARCHIVE`, `GLACIER`, Intelligent-Tiering's archive **Access Tiers**).
_Avoid_: archived (a lifecycle state), archive, frozen, deep, glacier

**Storage Class**:
The provider's name for how an object is stored (S3 `STANDARD`, `GLACIER_IR`, `DEEP_ARCHIVE`, …).
The stored fact on a **Location**; the **Storage Tier** and the **Readability** are derived from it.
_Avoid_: tier, class (unqualified)

**Tier Mapping**:
A connector's choice of which **Storage Class** each **Storage Tier** means on its bucket. Used only
when a request names a tier instead of a class.

**Access Tier**:
S3 Intelligent-Tiering's internal placement of an object (Frequent, Infrequent, Archive Instant,
Archive, Deep Archive Access). Recorded on the **Location** because it decides whether an
Intelligent-Tiering object is **Offline**.
_Avoid_: tier (unqualified), IT tier

**Readability**:
Whether a **Location**'s bytes can be read with a plain read right now: **Readable**, **Offline**,
**Retrieving**, or **Retrieved** until an expiry.
_Avoid_: availability (the resolve API's field name; `immediate` means Readable, `archived` means
Offline), accessible

**Readable**:
Bytes that answer a plain read now. Every **Online** and **Nearline** object, and an **Offline**
object while it is **Retrieved**.
_Avoid_: available, hot, immediate

**Placement Request**:
A request to change one **Representation**'s **Storage Class**, colder or warmer. One in flight per
Representation; **completed** when every **Location** reports the target class; **stalled** when
the provider has not acted within the stall window.
_Avoid_: tier request, move, transition, migration

**Retrieval**:
A request to make an **Offline** Representation **Readable** for a chosen number of days at a
chosen **Retrieval Speed**. **Retrieving** while in progress, **Retrieved** once readable,
**expired** when the readable period ends and the bytes are **Offline** again.
_Avoid_: restore (see **Restore**), recall, thaw, rehydrate

**Retrieval Speed**:
How fast a **Retrieval** is asked to complete: `Expedited`, `Standard` or `Bulk`, each with a
documented wait range that depends on the **Storage Class**.
_Avoid_: retrieval tier, restore tier, speed (unqualified)

**Stalled**:
The state of a **Placement Request** the storage provider has not acted on within the stall
window. Not an error; a new request may replace it.
_Avoid_: expired (reserved for **Retrieval**), timed out, stuck

**Restore**:
Either of two existing actions, never a **Retrieval**: copying an older version of a
**Representation** back as the newest (*version restore*), or taking an asset out of the trash
(*restore from trash*). The `assets:restore` permission predates this distinction and governs
**Retrieval**.
_Avoid_: using restore for bringing Offline bytes back

### Asset lifecycle

**Archived**:
The asset lifecycle state in which an asset is read-only and hidden from default listing. Says
nothing about where its bytes are: an Archived asset may be **Online** and an active one
**Offline**.
_Avoid_: archive (as a storage tier), cold

### Catalog structure

**Representation**:
One rendition of an asset's essence with a purpose (the source master, a viewing proxy, a
thumbnail set). Has one or more **Components** and a **Storage Tier**.

**Component**:
One file within a **Representation** (a single video file, or one frame of a sequence).

**Location**:
One physical copy of a **Component** in a storage root: the key, the object version, the
**Storage Class** and the **Readability** state.
_Avoid_: path, file, object (unqualified)

**Source Representation**:
A **Representation** whose purpose is the original essence (`source/*`), as opposed to a
*derived* one the platform rendered from it. Asset-level placement targets sources by default.
_Avoid_: master (fine in conversation; not a catalog term), original (an ambiguous purpose name)

### Collections

**Collection**:
A named set of **Items** in one tenant, with one **Owner**, optionally nested under one parent.
Unrelated to the Rekognition collection behind `face-collection` in Entities.
_Avoid_: folder, set, group, playlist

**Item**:
A reference to an asset, an asset segment or an entity held by a **Collection**, identified by its
ref key. It is present while it has an **Inclusion** and no **Exclusion**.
_Avoid_: member, entry

**Inclusion**:
One reason an **Item** is in a **Collection**: added by hand (manual) or added by a **Collection
rule**.
_Avoid_: source, origin

**Exclusion**:
A user's removal of a rule-included **Item**; the **Item** stays hidden until it is **Restored**.
_Avoid_: tombstone, suppression

**Restore** (collections):
Reversing an **Exclusion** so the **Item** reappears while a rule still includes it. Not the storage
**Restore** of bytes, and not **Recover**, which brings back a deleted **Collection**.
_Avoid_: undo, re-include

**Recover**:
Bringing a soft-deleted **Collection** back within its 30-day retention, through
`POST /collections/{id}/recover`. After the retention the **Purge** removes it for good.
_Avoid_: restore (that word means reversing an **Exclusion**), undelete

**Purge**:
The permanent removal of a deleted **Collection** subtree, started by a one-shot schedule 30 days
after the deletion. Nothing can **Recover** a purged **Collection**.
_Avoid_: hard delete, cleanup

**Collection rule**:
A saved criterion on a **Collection** that includes matching assets or entities automatically.
_Avoid_: dynamic rule, query

**Saved match**:
The Search-owned stored form of a **Collection rule**, which Search runs against changed documents.
_Avoid_: percolator query, subscription

**Backfill**:
Search's one pass over existing documents that reports the matches of a new or changed **Saved
match**.
_Avoid_: evaluation, sync

**Grant**:
A share of a **Collection** with a **Grantee** at a permission level.
_Avoid_: member, share record

**Grantee**:
A user, a team, or everyone in the tenant (a tenant-wide grant).
_Avoid_: principal, recipient

**Inherited access**:
Access a caller holds through a **Grant** on an ancestor. A child can raise it, never lower it.
_Avoid_: cascading share

**Orphaned collection**:
A **Collection** whose user or team owner no longer exists (the user was deleted or the team was
deleted, or a removed member's collections had no usable new owner). The tenant owns it until a tenant
admin reassigns it to a user or a team.
_Avoid_: unowned, abandoned

**Collection type**:
A tenant-level template for a **Collection**: name, icon, color, allowed item kinds, one Schema
block and its **Collection actions**.
_Avoid_: template, category

**Cover**:
The poster, banner and square images of a **Collection**, each taken from an asset, an upload or the
automatic choice.
_Avoid_: thumbnail, cover art

**Collection action**:
A configured entry in a **Slot** that runs a pipeline or opens a route for a **Collection** or a
selection of **Items**.
_Avoid_: button, shortcut

**Slot**:
A named place in the interface for **Collection actions**: the collection toolbar, the item menu or
the bulk bar.
_Avoid_: menu

**Relay**:
The single reader of a table's change stream that turns its rows into events with the row's version.
_Avoid_: outbox worker, stream consumer

## Placeholders

The knowledge base never names a real deployment. Examples use these placeholders instead:

| Placeholder | Stands for |
|---|---|
| `<resource-prefix>-<environment>` | The prefix every deployed resource name starts with: the deployment's resource prefix, a hyphen, and its environment name |
| `<account-id>` | The 12-digit AWS account id the deployment runs in |
| `<region>` | The AWS Region the deployment runs in, such as `us-east-1` |
| `<bucket-name>` | The name of an S3 bucket, such as a connector's storage bucket |
| `<tenant-id>` | The id of one tenant of the deployment |
