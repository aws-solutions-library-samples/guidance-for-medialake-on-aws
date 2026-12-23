---
part: using
---

# Assets

**You want to:** find your media in the library, change how the list looks, act on
one asset or many at once, and understand what an asset's own page shows you.

## What an asset is

An asset is one media item — a video, an image, an audio file, a document — together
with everything Media Lake knows about it: its files, its metadata, the pipelines that
have processed it, and the people, places and topics linked to it. The files
themselves are **representations**: the original, a viewing proxy, a thumbnail, a
transcript. One asset usually has several.

You do not create assets by hand. They appear when you upload files, or when a
connector finds files in storage and registers them. See
[Storage and integrations](20-storage-and-integrations.md) for connectors.

## Where it is

Click **Assets** in the left rail, or go to [the asset library](app:/assets). The page
is titled **Assets** — *Manage your media assets*. If you do not see **Assets** in the
rail, you do not have permission to view assets; see
[Users, teams and permissions](21-users-teams-permissions.md).

To add files, use the **Upload files** button (the cloud icon) in the top bar. It is
only shown if you are allowed to create assets.

## Changing how the list looks

Three controls sit at the right of the bar above the list:

| Control | What it does |
|---|---|
| **Fields** | Chooses which details each card shows, and in what order — drag a field to reorder it. |
| **Sort** | Orders the list by **Name**, **Type**, **Size**, **Date Created**, **Date Modified**, **Owner** or **Relevance**, ascending or descending. Hidden in table view, where you sort by clicking a column header instead. |
| **Appearance** | **View Mode** (**Grid**, **Compact Grid**, **List**, **Table**), **Card Size** (**Small**, **Medium**, **Large**), **Aspect Ratio**, **Thumbnail Scale** (**Fit** or **Fill**), and **Show Metadata**. |

These are your own preferences. They are remembered for you and shared by the other
browse pages — the collections list uses the same Sort and Appearance controls — but
they change nothing for anyone else.

The list loads more assets as you scroll; there is no page number to click.

A video card shows a still taken a few seconds into the video (three by default; your
administrator can change it). Rest the pointer on the card, or move to it with the
keyboard, to preview it in place; the preview starts at the same moment as the still.
A video still being processed shows its first frame, or a placeholder, until its stills
are ready.

## Acting on one asset

Each card carries its own actions. **Details** opens the asset's page; the others are:

- **Add to favorites** / **Remove from favorites**
- **Add to collection** — opens a picker where you can search your collections, or create a new one on the spot. See [Collections](14-collections.md).
- **Download** — opens the file in a new browser tab.
- **Share** — creates a share record and copies the asset's link to your clipboard. You will see *Share link copied*.
- **Add to bin** — puts the asset in the asset bin (below).
- **Delete** — asks you to confirm first. Only offered on the Assets page.

Actions that do not fit on the card are under **More actions**.

## Acting on many assets: the asset bin

A plain click on a card opens it. To select instead:

- **Cmd-click** (macOS) or **Ctrl-click** (Windows, Linux) toggles one card.
- **Shift-click** selects every card between the last one you selected and this one.

Every asset you select is added to the **Asset Bin** automatically. Open it from the
bin button in the top bar; the button shows how many assets it holds. From the bin you
can:

- **Add to collection** — put them in one collection.
- **Run a pipeline on** *n* **assets** — pick a pipeline and run it on them. Only pipelines that can run on those assets are listed. Launching creates a run group and opens the bin's **Activity** side on it, where you follow it (see below); [Running and watching](09-running.md) explains run groups.
- **Download** *n* — one zip of their files (see [Pipeline runs, downloads and the Activity side](#pipeline-runs-downloads-and-the-activity-side) below).
- **Clear All** — empty the bin.

Deselecting a card does not take it out of the bin; remove it from the bin itself.

### Social reframing from the bin

Social reframing is on unless your administrator turned it off at deployment
(`reframe.enabled: false`). When it is off, the asset page shows no **Reframe** button and
the Social-Reframe, Smart-Crop-Analyze and Batch-Download pipelines are not installed.

Pick **Social-Reframe** under *Run a pipeline* with one or more videos (or moments) in the
bin. Its form asks for the **aspect ratios** you want (9:16 for Reels, Shorts, TikTok and
Stories; 1:1 and 4:5 for feeds; 16:9 and 1.91:1 for landscape), the **framing** (center
crop fills the frame and cuts the edges; letterbox keeps everything with bars; smart crop
lets Elemental Inference follow the action, for vertical and square ratios only) and the
**resolution** (720, 1080, or match the source). Each video gets one rendition per ratio,
registered on the asset as a **Reframed Copy** deck in its Files rail; a moment is reframed
as that range only, and its deck carries a **Clip** pill with the time window.

When every run of the batch has finished, **Batch-Download** makes one zip of everything
the batch produced and announces it with a notification. Launching the batch needs the
download permission, since the zip is made on your behalf; without it, the launch is
refused and the message says so. A batch that produced nothing makes no zip.

### Pipeline runs, downloads and the Activity side

The bin's **Activity** side is where everything you set off from the bin is tracked.
**Pipeline runs** lists every run group you launched, newest first: how many items have
started, which are running, done or failed, a **Retry failed starts** button when some
never started, and each item with its state. The newest (or the one you just launched)
is open; click another to open it. The list is yours, kept by Media Lake rather than
the browser, so it is the same on every device you sign in on. It shows the ten most
recent; **Show older runs** loads ten more. The × takes a run off your list on every
device; the runs themselves continue, and nobody else's list changes.

Below it, **Downloads** lists your downloads, newest first: a zip the bin or a
batch made, a single file, or one waiting for an archived original to be restored.
**Download** creates the link when you press it, so links never go stale; a zip stays
available for five days. The **×** on a finished download deletes its prepared zip after
you confirm, and anyone holding a link to it loses it; the × on a download still being
prepared cancels it at once.

A moment card's **Add to bin** puts just that moment in the bin. Its row shows the time
range (in → out), the frame at its in point with its length on it, and the asset it is
from. Tick a row's checkbox (or press Space on it) to select it; the play button on the
row opens the asset at the moment, with the player at the in point. Moments run through
pipelines and drop onto the [video editor](17-video-editor.md) timeline as that range
only.

## The asset's page

Open an asset with **Details**, or by clicking its card. The page has a header, the
media in the middle, and a panel on each side.

**The header** has a back button, which returns you to the page you came from (the asset
list if you opened the asset from a link), and a breadcrumb naming where you came from —
**Search Results** takes you back to your search with its words and filters. When you
arrived from a list such as search results, previous and next buttons step through that
list. Then **Download**,
**Edit video** (video assets only; it opens the [video editor](17-video-editor.md)),
and a **More actions** menu with **Copy Link**, **Open in New Tab** and, for images
you can edit, **Edit thumbnail**.

**Layout buttons** in the header change how the page is divided:

| Layout | Key | What you get |
|---|---|---|
| **Balanced** | 1 | Both panels — for browsing. |
| **Metadata focus** | 2 | Files collapsed; metadata takes a third of the page. |
| **Theater** | 3 | Both panels collapsed; the media takes the page. |

**For a video**, the controls sit along the bottom of the picture: the scrubber (hover it
to preview a frame); volume, captions and playback speed on the left; back 10 seconds, back a
frame, play, forward a frame and forward 10 seconds in the middle; and a toggle that shows the
timecode over the picture, and fullscreen, on the right. When you opened the asset from a search
result, a highlighted band above the scrubber marks the moment that matched; click it to jump
there. The timeline of segment lanes sits below the player.

**The left panel** is about the files:

- **Files** — every representation, with its versions. **Play** loads a particular file into the player. See [Versions](#versions) below for the version history.
- **Embedded** — metadata read out of the file itself (read-only). **Browse all embedded metadata** opens a searchable list you can export as JSON or CSV.
- **Pipelines** — the runs that have processed this asset. Open one to see its detail.
- **Related** — assets this one was derived from, assets derived from it, and linked assets, each listed by name. An edit's source clips appear under **Derived from** once its EDL is imported. **Open relationship graph** draws them.

**The right panel** is about what is known:

- **Metadata** — title, description and tags, then each metadata namespace your schema defines. Click a field to edit it if you have access. In a namespace under review, your save is held as a candidate until someone promotes it. [Entities and schema](15-entities-and-schema.md) explains namespaces.

  Each namespace card lists its fields in the order its block sets. A block puts each field in one of three states. A field on the card is a row. A field under more waits behind the **＋ N more fields** pill at the bottom left of the card, and one click shows it. A hidden field is not drawn on the card at all, and the pill does not count it. Fields the block does not name (extra keys a pipeline wrote) are behind the pill, or hidden, as the block's **Unnamed keys** setting says. Hidden is a display setting, not security: a hidden field is still stored, returned by the API, searched, exported and shown in a version's history. Who decides what is shown, and how, is in [The schema](15-entities-and-schema.md#the-schema-fields-and-blocks). The same order and states apply to the metadata cards on an entity's page and to the details of a row in the **Segments** lanes, where the pill reads **＋ N more**. A row in a lane takes its title and its confidence from the fields its block names for them.
- **Entities** — the people, places and topics linked to the asset. **Link entity** adds one.
- **Segments** — time-coded data written by pipelines, such as shots and transcripts, in lanes. Click a transcript line to seek to it. Only shown for video and audio assets.
- **Comments & Reviews** — the discussion about this asset and its review rounds. [Review](16-review.md) covers reviews.

Keyboard: **[** and **]** toggle the left and right panels, and **?** shows every
shortcut on the page. The arrow keys move to the previous or next asset, except on a
video, where the player's own shortcuts apply: **Space** plays or pauses, **K** pauses and
resets the speed, **←** and **→** step one frame (**Shift** for ten), **Ctrl** (**⌘** on a
Mac) with **←** or **→** rewinds and plays or plays and rewinds, **Home** and **End** jump
to the start and end, **L** and **Shift+L** change the speed, **S** mutes, **\** and
**Shift+\** change the volume, **D** turns captions on or off, **B** shows the timecode
over the picture, and **F** toggles fullscreen. On a video, use the header's previous and next buttons to move between assets.

## Versions

When a file in a versioned S3 bucket is overwritten, the new bytes become the next version of
the same asset rather than a new asset. A file's card in **Files** shows its current version
(for example `v3`) without being opened. Open the card, then **Version history**, to see every
version, newest first. Each version shows when it was recorded, how many
renditions were made from it, and whether it is the **Current** one. A version marked
**Recorded late** arrived after a newer one was already known; **Imported** came from the
bucket's history during a sync.

- **Play** and **Download** use that version's own bytes. **View** shows its metadata as it was.
- **Restore** copies the version's bytes back as the newest version; nothing is overwritten.
  It asks for confirmation, then shows **Restoring…** until the copy arrives, usually within a few
  seconds, and tells you when it has. One restore runs at a time per file.
- **Restore** is only offered if you can edit the asset, and not for a version whose bytes are
  already the current version's.
- A version shown as **Unavailable** no longer has its bytes in storage (removed from S3, or
  overwritten in a bucket without versioning). It stays in the list but cannot be played or
  restored.
- The line under the asset's title says how many versions it keeps (10 by default). When there
  are more, the oldest drop out of the history; their bytes stay in your bucket.

## Duplicate review

When an incoming file matches an asset you already have, it can be held for review
instead of becoming a second copy. If you can edit assets, the **Duplicate review**
page ([open it](app:/assets/duplicate-review)) lists the held candidates. For each one
you choose **Confirm link**, **Keep independent**, **Merge into canonical** (only for a
match within the same connector) or **Discard**; the page states what each choice will
do before you commit.

## Tips

- Searching is usually faster than scrolling. The bar at the top of every page searches the whole library — see [Search](13-search.md).
- A link copied from the asset's page keeps you on the same asset; share it rather than describing where to find something.
- Collections organise assets without moving or copying them. Adding an asset to a collection never changes the asset.

## When it goes wrong

- **The list is empty: "No assets found — Upload assets or adjust your filters to see results here."** Nothing has been registered yet, or nothing you are allowed to see. Upload a file, or check with an administrator that your connectors have run.
- **"The restore of v3 failed: storage could not copy the file back."** The bytes were removed from the bucket, or the connector cannot write to it. The file was not changed. Check that the version is still in the bucket and that the connector's upload permission is read and write.
- **"Another version of this file is being restored."** Wait for that restore to finish; the history shows it while it runs.
- **"Access Denied" instead of the page.** You do not have permission to view assets. Ask an administrator; [Users, teams and permissions](21-users-teams-permissions.md) explains how access is granted.
- **"Asset unavailable — This asset doesn't exist, or you don't have access to it."** The link points at an asset that was deleted, was mistyped, or is outside your access — the app deliberately cannot tell you which. Use **Back to Assets**.
- **The player says "Unable to load player" or "Failed to load video".** The playable file is missing or still being produced. Check the **Files** tab for a proxy, and **Pipelines** for a run that is still going or failed.
- **"Download failed" or "Could not create share link".** The request was refused or failed; try again, and if it keeps failing your role may not allow downloading or sharing.
- **"Could not add to collection" or "Some items could not be added".** You may not be allowed to add to that collection, or some assets were refused. Open the collection and check which assets arrived.
- **I cannot edit a metadata field.** The namespace is read-only for you: hover the field for "You don't have edit access to this namespace". Editing needs a grant on that namespace.
- **My edit says "Saved as candidate — pending review".** The namespace requires review. The value goes live when someone promotes it.
- **No Edit video button.** The editor is only available for video assets.
- **A card does not open when I click it.** If you were holding Cmd, Ctrl or Shift, the click selected the card instead. Click again without a modifier.
