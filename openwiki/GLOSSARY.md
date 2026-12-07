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

## Placeholders

The knowledge base never names a real deployment. Examples use these placeholders instead:

| Placeholder | Stands for |
|---|---|
| `<resource-prefix>-<environment>` | The prefix every deployed resource name starts with: the deployment's resource prefix, a hyphen, and its environment name |
| `<account-id>` | The 12-digit AWS account id the deployment runs in |
| `<region>` | The AWS Region the deployment runs in, such as `us-east-1` |
| `<bucket-name>` | The name of an S3 bucket, such as a connector's storage bucket |
| `<tenant-id>` | The id of one tenant of the deployment |
