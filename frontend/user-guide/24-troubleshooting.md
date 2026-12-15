---
part: reference
---

# Troubleshooting

**You want to:** find out why something is missing, refused or not working, and
what to do about it.

Each chapter ends with a **When it goes wrong** section for its own area. This page
is the index: find your symptom, then follow the link. The **?** in the top bar
searches every chapter if your symptom is not listed.

## Something is missing

| Symptom | Likely cause | Where to look |
|---|---|---|
| An area is not in the left rail | You have no permission for it | [Users, teams and permissions](21-users-teams-permissions.md) |
| A button (Create, Upload, Edit, Share, Delete) is not there | Your access does not include that action | [Users, teams and permissions](21-users-teams-permissions.md) |
| "Access Denied" instead of a page | As above, for the whole page | [Users, teams and permissions](21-users-teams-permissions.md) |
| No setup checklist on the Setup page | You are not a tenant or platform administrator | [Getting started](11-getting-started.md) |
| No **Edit video** on an asset | The asset is not a video | [Assets](12-assets.md) |
| No Semantic switch, scope pill or profile picker in search | Your workspace does not offer it | [Search](13-search.md) |
| Edit, Smart Rules, Share or Delete missing on a collection | Your access to that collection does not include it | [Collections](14-collections.md) |
| Review Types or Review Queues missing in Settings | They need review administration rights | [Content reviews](16-review.md) |
| Themes and Branding tabs missing | You are not a tenant administrator | [Workspace settings](22-workspace-settings.md) |
| Delete Tenant missing | Only inactive or suspended tenants can be deleted | [Platform administration](23-platform-administration.md) |

## Something is empty

| Symptom | Where to look |
|---|---|
| "No assets found" | [Assets](12-assets.md) — nothing registered yet, or nothing you may see. Load sample data to look around ([Getting started](11-getting-started.md)). |
| "Search is not configured yet" | [Search](13-search.md) — an administrator must publish a search profile ([Workspace settings](22-workspace-settings.md)). |
| "Nothing matches yet" on a collection with rules | [Collections](14-collections.md) — check each rule's state and match count, then **Sync now**. |
| "Your catalog is empty" in Templates | [Templates](19-templates.md) |
| The Pipelines list is empty on a fresh deployment | [Orientation](01-orientation.md) |
| No entity types to filter by | [Entities and schema](15-entities-and-schema.md) |

## Something is refused

| Symptom | Where to look |
|---|---|
| Save is refused and a node is ringed in red (`PIPE_009`, `PIPE_011`, `PIPE_014`, …) | [Building on the canvas](04-canvas.md) |
| Deploy fails | [Deploying](08-deploying.md) |
| An import says a resource is not eligible, or a name is already taken | [Templates](19-templates.md) |
| "Too many imports are already running in this tenant" | [Templates](19-templates.md) |
| Creating a connector fails (bucket already connected, no worker version, region) | [Storage and integrations](20-storage-and-integrations.md) |
| An integration cannot be deleted | [Storage and integrations](20-storage-and-integrations.md) — it is still referenced. |
| A permission set cannot be deleted or edited | [Users, teams and permissions](21-users-teams-permissions.md) |
| A metadata field will not take your edit | [Assets](12-assets.md) — the namespace is read-only for you, or needs review. |
| Approve and Request Changes are greyed out | [Content reviews](16-review.md) — complete the required checklist first. |

## Something does not run

| Symptom | Where to look |
|---|---|
| A pipeline never starts | [Triggers](06-triggers.md) — is it deployed, and do the filters match? |
| A downstream pipeline never starts | [Connecting pipelines together](07-connecting-pipelines.md) |
| A run is stuck `running`, or you cannot find a run | [Running and watching](09-running.md) |
| A pipeline is not offered in the asset bin | [Running and watching](09-running.md) — it must be deployed and accept the selected asset types. |
| The connector stays Paused, or sync is refused | [Storage and integrations](20-storage-and-integrations.md) |
| Objects are piling up in a DLQ | [Storage and integrations](20-storage-and-integrations.md), then [Platform administration](23-platform-administration.md) for the failed-messages inbox. |
| The assistant says it is not available, or keeps loading | [The assistant and agents](18-assistant-and-agents.md) |

## Something does not play or load

| Symptom | Where to look |
|---|---|
| "Unable to load player" / "Failed to load video" | [Assets](12-assets.md) — the playable file is missing or still being produced. |
| Sample data previews show a placeholder | Expected: sample records have no media files ([Getting started](11-getting-started.md)). |
| "Preview failed" in the video editor | [Video editor](17-video-editor.md) — your edits are intact. |
| The editor's timeline is gone after a reload | [Video editor](17-video-editor.md) — the editor does not save. |

## Tours and help

| Symptom | What to do |
|---|---|
| No welcome dialog | Already answered in this workspace, or turned off by an administrator. Use **Help**. |
| A tour card says the part "isn't showing right now" | Continue — the element needs a permission you lack, or has not loaded. |
| A tour stopped | You left its page; resume it from **Help** or your menu → **Tours**. |
| Sample data could not be fully added or removed | Retry **Remove sample data**; it only acts on what is left. |

## Still stuck

Before you report a problem, note the page address, what you clicked, and the
exact message on screen. For a pipeline, include the pipeline id and the execution
id from [Running and watching](09-running.md); for an import, the import job shown
in [Templates](19-templates.md). An exact message is what makes a problem findable
in this guide and in the logs.
