---
part: pipelines
---

# Templates

**You want to:** find a ready-made pipeline or package in the catalog, import it with
the values and integrations it needs, follow the import to the end, and fix or update
it afterwards.

For a guided first import, start with
[Your first pipeline, from a template](02-first-pipeline.md): it imports the learning
pack step by step. This chapter is the reference for everything around that walk.

## What the catalog holds

Go to **Workflows → Templates**. The page has two
tabs: **Catalog**, which is what has been published to your tenant, and **Imports**,
which is what your tenant has done with it.

Each catalog entry has a **Content type**:

- **Package** — several resources released together: pipelines and the prompts,
  schemas and other pieces they depend on. A package is imported whole; its resources
  cannot be imported one at a time.
- **Resource** — a single published resource.

Importing never links you to the template. It creates **your** copy, and the template
does not change it afterwards — moving to a newer release is an explicit update (see
below).

**Featured packages** sit above the list as cards, each with its resource count and
tags; the rail hides itself when there is nothing to feature. **View package** opens
one; **Browse all templates** jumps to the full list.

## Find an entry

Above the list:

- **Search templates** matches name or description.
- **Content type**, **Category** and **Required integration** narrow the list. Each
  value shows how many entries it would leave you with.
- Applied filters appear as chips under **Filtered by**; remove one with its ×, or
  **Clear all**.
- The count beside the filters reads *8 of 8*, plus *Filtered from 12* when you have
  narrowed the list.

The list's default order is packages first, then resources, alphabetical within each.
Click a column header to sort by that column instead. The **Status** column shows
badges: **Imported** (you already run something from it), **Deprecated** (still
listed, demoted to the bottom in the default order) and **Region restricted**.

More columns are available from the column manager and start hidden: **Integrations**,
**Configuration** (whether it will ask you for values), **Resources**, **Live
resources**, **Imported version**, **Last imported** and **Destinations**. Turn on
**Configuration** and **Integrations** when you are comparing entries and want to know
which ones will stop and ask you something. Click a row to open the entry.

## Read an entry before importing

The entry page shows the newest release. [Your first pipeline](02-first-pipeline.md#2-read-the-release)
explains the release picker, **What changed** and **What this creates**. Beyond those:

- **Variables** lists what the import will ask for, each marked **Required** or
  **Optional** with its default.
- **Required integrations** lists the integrations its nodes need, or says *This entry
  needs no integration bindings.*
- The eligibility banner reads **Eligible for import**, or **Cannot be imported
  here —** followed by the gate that blocks it: **Availability**, **Platform version**,
  **Publication**, **Region**, **Platform capabilities** or **Required integrations**.
  When an entry is blocked, the **Import** button is not offered.
- If you already run resources from this entry, a note says so and links to **View the
  import that created them**. *Importing again creates an additional, separate copy —
  it does not update what you already run.* To move to a newer version, update the
  existing import instead.

## Import

Press **Import** followed by the version. The import page has three parts.

**Variables.** One field per variable, shaped by its type: a text or number box, a
choice list, a switch, or a JSON editor. A field with a default shows it as
*Default: …*; leave it empty to use it. Under each variable the page says which
resources use it (*used by …*) and whether it *names the resource*. Required values
you have not filled are marked *Required, not yet supplied*, and a counter says how
many are still missing.

**What will be created.** The plan — the exact set of resources this import creates,
in dependency order — updates as you type. It is the same table the running job will
show. If the template's own declarations have problems, they are listed above it.

**Integration bindings.** Shown here for information only. Any required binding that
is not resolved automatically pauses the import later, at `awaiting_bindings`, where
you choose or create the integration.

Press **Import**. You may submit with values or bindings still missing: the page warns
that the import will pause at `awaiting_bindings` until they are supplied. Submitting
starts an **import job** and the page becomes that job.

## Answer a paused import

A job in `awaiting_bindings` shows **Integration bindings**: one control per node and
requirement, labelled with the node it is for, because two nodes needing the same kind
of integration are two separate decisions.

- **Choose an integration** lists only your integrations that match the requirement.
  *Needs a … integration* says which provider and authentication method fits.
- **Create integration** opens the integration form for that node when you have no
  match yet. When you finish, you return to the same control.
- If the chosen integration lacks some access, a note says the resource *will be
  created but left inactive until the scopes are granted.*

**Resume import** stays disabled while anything is unanswered (*N requirement(s) still
unanswered.*). Integrations themselves are covered in
[Storage and integrations](20-storage-and-integrations.md).

## The Imports view

Open the **Imports** tab. The address ends in `?view=imports`, so you can bookmark or
share it.

The strip at the top counts, across your whole tenant: **Running**, **Awaiting
input**, **Needs recovery**, and **Import slots** in use against the limit. Below it is
the history, newest first, with each job's **Entry**, **State**, **Progress**, who
started it (**By**) and when (**Started**). Filter it by **State**; click a row, or
**Open job**, for the job page.

## Follow an import job

A job page refreshes itself every few seconds while you have it open. At the top is the
state, exactly as the platform names it, with one sentence on what it means:

| State | What it means |
|---|---|
| `pending` | Accepted. Nothing has been created yet. |
| `validating` | Checking the plan and your inputs. |
| `awaiting_bindings` | Waiting for input. Nothing more is created until it arrives. |
| `awaiting_conflict_resolution` | An update waiting for your decision on resources both sides changed. |
| `in_progress` | Creating resources in dependency order. |
| `completed` | Everything planned was created. |
| `partial_failed` | Some resources were created and at least one failed. |
| `failed` | Nothing was created. |
| `cancelled` | Stopped. Anything already created is still in your tenant. |
| `rolled_back` | Everything this import created was removed. |
| `partial_rolled_back` | Some resources were removed; at least one was kept or refused. |

Progress is a count — *3 of 5 created* — never a time estimate. The resource table
gives each row its status: `pending`, `created`, `created_inactive` (exists but is not
switched on), `reused` (you already ran it, so the import adopted it instead of making
a second copy), `failed` or `skipped`. A failed row explains the refusal in plain words
and names the service that refused.

The buttons are exactly the actions the job allows right now; a finished job simply has
fewer of them:

- **Retry** — try the failed part again.
- **Cancel import** — stop. What was created stays.
- **Roll back** — remove what this import created. The confirmation lists what will be
  deleted; anything you changed since the import is kept and reported, and a resource
  whose owner refuses deletion is reported, not forced. Afterwards the import is
  finished; recovery is a fresh import.
- **Activate inactive resources** — switch on `created_inactive` resources once their
  integration has the access it needs.
- **Resolve conflicts** — for an update waiting on your decisions.

A cleanly completed import has no **Roll back**: *removing a healthy import is not
available in this release.*

## Update to a newer version

When a newer release of the template exists, the pipeline shows **Update available:
v…** in the Pipelines list and on its canvas header. Updates start from the import job
that created it, under **Update to a newer version**:

1. **Preview update** reads your resources and shows, per resource, what would happen:
   **Will be updated**, **New in this version**, **No change**, **No longer in the
   template**, **Cannot be updated** or **Needs a decision**.
2. A resource needs a decision when both the template author and your tenant changed
   the same thing. The panel shows **Originally**, **Yours now** and **New template**
   side by side; choose **Keep my version**, **Merge** or **Take the template's
   version**.
3. **Update to …** starts it. If you have not decided everything, **Start update to …
   and decide as it goes** starts anyway and parks at `awaiting_conflict_resolution`;
   answer there and press **Apply these decisions and continue**. An update is its own
   job, listed in **Imports** with *· update* after the entry.

## When it goes wrong

- **"Your catalog is empty."** Nothing has been published to your tenant yet. If you
  expected entries, the platform team publishes them.
- **"No results for these filters."** Use **Clear search** or **Clear filters**.
- **"Showing a reduced listing."** The catalog is answering from a fallback: search,
  filters, counts or ordering may be withdrawn, and the banner says which. Browse what
  is there, or try again later.
- **"That entry could not be opened."** It was withdrawn or is not published to your
  tenant.
- **"The preview could not be produced."** The server could not plan the import. Try
  again, or reopen the entry.
- **"Too many imports are already running in this tenant."** Every **Import slot** is
  in use. Wait for a running import to finish.
- **"You already run a different version of this resource."** Import makes copies; it
  does not change versions. Open the import that created it and update that.
- **"This resource's name is already taken in this tenant…"** and other resources in
  the import point at it by name, so it cannot be renamed automatically. Rename or
  remove the conflicting resource, then import again.
- **"The resource was created but not switched on…"** Its integration is missing or
  lacks access. Grant it, then use **Activate inactive resources**.
- **A row says "may exist — needs reconciliation".** It is unclear whether the
  resource was created. Check by hand before retrying, so a retry does not make a
  second copy.
- **"This import stopped waiting for input and can no longer be resumed."** Start a
  fresh import.
- **"This template needs a newer version of Media Lake than is deployed here"** or
  **"Importing this entry has been turned off by an administrator."** Nothing you can
  change from this page; ask your platform team.
- **The import worked but the pipeline does nothing.** Imported pipelines arrive as
  drafts. Open it and deploy it — [Deploying](08-deploying.md).

Next: [Storage and integrations](20-storage-and-integrations.md).
