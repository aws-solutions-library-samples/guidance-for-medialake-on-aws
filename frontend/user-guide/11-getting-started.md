---
part: using
---

# Getting started

**You want to:** find your way around Media Lake for the first time, and know
where to turn when you are stuck.

Media Lake keeps three things together: your **media** (assets), what is known
about it (**metadata**, **collections**, **entities**), and the **pipelines** that
process it automatically. Everything you do is one of: bring media in, find it,
organise it, review it, or automate work on it.

## The first time you sign in

The first time you open a workspace you are greeted with a short **Welcome to
Media Lake** dialog. Nothing starts until you pick something:

| Choice | What happens |
|---|---|
| **Take the tour** | Starts **Media Lake basics**, an interactive tour of about three minutes. |
| **Open the checklist** | (Administrators only.) Opens the **Setup** page with the setup checklist. |
| **Load sample data** | Adds a small starter set to look around with — see [Sample data](#sample-data). |
| **Open the guide** | Opens this guide. |
| **Skip for now** | Closes the dialog. |

Whatever you choose, the dialog does not come back. Everything in it stays
available from **Help** (the **?** in the top bar) and from your menu (your
initials, bottom-left): **User Guide & Setup** and **Tours**.

The welcome is shown once per workspace. If you belong to more than one tenant,
you are greeted again in each one, because each is set up separately.

## Guided tours

Tours point at the real app rather than at pictures of it. A card next to the
highlighted element explains it; **Next** and **Back** move between steps, and
**Esc** or the **×** ends the tour.

Some steps ask you to do something — "Click Assets in the rail". The highlighted
element stays clickable, the card says **Your turn — do it on the page to
continue**, and the tour moves on by itself once you have done it. If you would
rather not, use **Skip this step**.

Tours adapt to what you can do. A step about a button you do not have permission
to use is left out, and a step whose element is not on screen (an empty list, a
page still loading) is either skipped or shown with a note saying so — a tour
never waits forever.

If you leave the page a tour is on, it pauses and remembers where you were.
Resume it from **Help** or from your menu → **Tours**.

### Which tours there are

**Media Lake basics** covers navigation, search, uploading, your library,
collections, workflows, the assistant, and Help. Each area also has its own short
tour — Assets, Search, Collections, Entities & schema, Review, the video editor,
Workflows, the canvas, Templates, Agents & the assistant, and Settings — and
administrators get tours for connecting storage, managing access, and platform
administration.

The first time you open an area that has a tour, a small card in the corner offers
it. Choosing **No thanks** or **×** means it is not offered again; the tour is
still in the **Tours** list.

## Setting up a workspace

If you administer a tenant, the **Setup** page (**User Guide & Setup → Setup**, or
your menu) shows **Set up this workspace**, a checklist of what makes a tenant
usable:

1. **Connect storage** — add a connector so Media Lake can ingest your media
   ([Storage and integrations](20-storage-and-integrations.md)).
2. **Add service credentials** — the AI providers and services your pipelines
   call (recommended).
3. **Invite your team** — [Users, teams and permissions](21-users-teams-permissions.md).
4. **Create your first pipeline** — start from a template
   ([Your first pipeline](02-first-pipeline.md)).
5. **Bring in media** — upload a file. Sample data lets you look around first,
   but it does not tick this item: only real media does.
6. **Make it yours** — logo and colours (recommended).
7. **Take the basics tour** (recommended).

Each item ticks itself off from the workspace's real state — a connector exists,
someone else has joined, a pipeline exists — so the list cannot claim work that
was not done. **Do it** opens the page where the work happens, and **Show me**
starts a tour of it. Items marked **Recommended** do not hold up "all set".

Platform administrators also see **Set up the platform**: review regions, create a
tenant, set tenant defaults, look over observability, and decide on onboarding
([Platform administration](23-platform-administration.md)). Items the product
cannot observe (reviewing regions, say) have **Mark done**, which only affects
your own copy of the list.

## Sample data

A new workspace has nothing to search or organise. **Load sample data** adds:

- a collection, **Sample: Getting started**;
- four catalogue records in it — an image, a video, an audio file and a document;
- two entities, a person and a location.

The records are catalogue entries without media files, so their previews show a
placeholder. They are good for trying search, collections, selection and the asset
bin — not for testing processing.

Before anything is added, Media Lake asks whether pipelines may process the
records. **Let pipelines process the sample records** is off by default: with no
file to read, a matching pipeline would start and fail. Turning it off needs
permission to manage pipelines; without that permission the dialog says that
matching pipelines will run. The choice applies only to the sample records as they
are added — anything that happens to them later (an edit, a new version) triggers
pipelines as usual. To see a
pipeline work, use the learning pack in [Your first pipeline](02-first-pipeline.md).

While sample data is loaded, the Setup page says so. **Remove sample data**
asks first, then deletes exactly the records that were added for you — nothing
else, even if it has a similar name. Removal is available to the person who
loaded the set; anyone allowed to delete assets can also delete them by hand. Deleted assets and collections leave every
list straight away.

## Help, from anywhere

The **?** in the top bar opens **Help** beside the page you are on:

- **Search the guide** — every chapter, including the node reference.
- **Tours for this page** — start, resume, or replay.
- **About this page** — the guide chapters that explain where you are.
- **Setup checklists** and **All tours**.

Guide links from Help open in a new tab, so nothing you are editing is lost.

The user menu (your initials, bottom-left) has **User Guide & Setup** (this guide,
with the **Setup** page) and **Tours** (every tour, with your progress).

## When it goes wrong

- **No welcome dialog appeared.** You have answered it before in this workspace,
  or an administrator turned off **Greet new users automatically** (Settings →
  General). Tours and checklists are still under **Help**.
- **A tour card says "This part of the page isn't showing right now".** The
  element it explains is not on screen — usually it needs a permission you do not
  have, or the page is still loading. Continue; the rest of the tour works.
- **A tour stopped when I clicked a link.** It paused because you left its page.
  Resume it from **Help**.
- **"Couldn't add all of the sample data."** Some records were refused (for
  example, a type that is switched off in your tenant). What was added is still
  listed and can be removed.
- **"N sample items couldn't be removed."** Those deletes failed; the rest are
  gone. Try **Remove sample data** again — it only retries what is left.
- **There is no setup checklist.** It is for tenant and platform administrators;
  ask yours.
- **The rail is missing an area.** You do not have permission for it. See
  [Users, teams and permissions](21-users-teams-permissions.md).

More symptoms, by area, are in [Troubleshooting](24-troubleshooting.md).
