---
part: using
---

# Video editor

**You want to:** cut a video together from footage already in Media Lake — put
clips on a timeline, trim and split them, and play the result back.

The video editor is a sketch pad. It runs entirely in your browser, makes no
changes to your assets, and keeps nothing when you leave the page. Use it to try a
cut, check timings, or show someone an idea — not to produce a deliverable.

## Two ways in

| Entry | Where | What you get |
|---|---|---|
| **Video Editor** in the rail | [app:/editor](app:/editor) | A blank, **Standalone** session with one empty video track. You bring clips in from the asset bin. |
| **Edit video** on an asset | The header of a video asset's page ([Assets](12-assets.md)) | The same editor with that asset already on the timeline, and the asset page's side panels still beside it. **Back to asset** returns you. |

**Edit video** only appears on video assets. The **Video Editor** rail item needs
permission to edit assets; if you do not see it, ask your tenant administrator
([Users, teams and permissions](21-users-teams-permissions.md)).

## The screen

From top to bottom:

- **Preview** — the player. The slider under it (**Seek**) scrubs through the
  sequence; the timecodes either side show the playhead position and the total
  length.
- **Transport bar** — **Go to start**, **Play** / **Pause**, **Go to end**, the
  playhead timecode, **Playback rate** (0.5×, 1×, 1.5×, 2×; preview only), then
  **Split at playhead**, **Delete selected clips**, **Undo** and **Redo**.
- **Timeline** — a ruler, then one row per track, labelled **Video**, **Audio** or
  **Overlay**. **Zoom out** and **Zoom in** sit at the top right, with the current
  scale in pixels per second.

## Adding clips from the asset bin

In the standalone editor, clips come from the **Asset Bin**:

1. In your library, add the videos you want to the bin (each card's actions
   include adding it to the bin).
2. Open the **Asset Bin** from the top bar. It stays open beside the editor.
3. Drag a video from the bin onto the timeline. While you are over it, the
   timeline shows **Drop to add to the timeline**.
4. Let go. The video is added as a new clip after whatever is already on the
   timeline, and you see **Added "…" to the timeline**.

A **segment** of a video in the bin — a moment you added from search or from a
lane, shown with its in and out times — drags the same way and becomes a clip of
just that part of the video. To add several at once, select them in the bin and
drag any one of the selected items: they land one after another in the order they
appear in the bin.

Only videos and time segments of videos can be dragged from the bin — images,
audio, documents, and page or region segments stay put. The bin is also where you run pipelines on a selection
([Running and watching](09-running.md)); that does not affect the editor.

## Editing on the timeline

- **Select** a clip by clicking it. **Shift**-click adds more clips to the
  selection.
- **Move** a clip by dragging it left or right, or up and down to another track.
- **Trim** a clip by dragging its left edge (**Trim start**) or right edge (**Trim
  end**). A trim can never reach past the beginning or end of the source video, and
  never makes a clip shorter than 50 ms.
- **Snap** — moves and trims snap to clip edges and to the playhead when you get
  close, so clips butt up cleanly.
- **Split** — put the playhead over a clip and choose **Split at playhead**. The
  button is disabled when there is no clip under the playhead.
- **Delete** — **Delete selected clips** removes them and leaves a gap. Ripple
  delete (closing the gap) is keyboard-only: **Shift+Delete** or **Alt+Delete**.
- **Move the playhead** by clicking the ruler, or with the **Seek** slider.

Every edit goes through **Undo** / **Redo**. A drag is recorded once, when you let
go, so one undo reverses one whole move or trim.

## Keyboard shortcuts

Shortcuts work anywhere on the page except while you are typing in a field. The
transport bar shows the most-used ones as a reminder.

| Keys | Action |
|---|---|
| **Space** or **K** | Play / pause (**K** pauses) |
| **L** | Play |
| **Home** / **End** | Go to start / end |
| **S** or **⌘/Ctrl+K** | Split at playhead |
| **Delete** / **Backspace** | Delete selected clips |
| **Shift** or **Alt** + **Delete** | Ripple delete selected clips |
| **⌘/Ctrl+Z** | Undo |
| **⌘/Ctrl+Shift+Z** or **⌘/Ctrl+Y** | Redo |
| **+** / **−** | Zoom the timeline in / out (when the timeline has focus) |

## How preview works

The preview normally assembles the sequence and plays it as one stream. When that
is not possible or not needed, it switches from clip to clip instead and shows a
**Direct preview** badge in the corner of the player. Both play the same edit; the
badge only tells you which method is in use.

Tip: zoom in before trimming. At the closest zoom one second of video spans about
2000 pixels, which makes frame-level trims easy.

## When it goes wrong

- **"Only video assets can be added to the timeline."** You dropped something that
  is not a video. Only video clips are supported.
- **"Couldn't add … to the timeline."** The editor could not load or read the
  video's playable file. Open the asset's page to check it plays there
  ([Assets](12-assets.md)), then try again.
- **A clip jumps back after you drag it.** The move would have overlapped another
  clip (or landed on a locked track), so it was refused and the timeline left as
  it was.
- **"Preview failed. Your edits are intact — try seeking or reloading."** The
  player hit an error; the timeline itself is fine. Seek somewhere else, or reload
  — but remember a reload discards the session.
- **Edit video is missing on an asset.** The asset is not a video. Opening the
  editor address directly for another asset type shows **The editor is only
  available for video assets.**
- **Your timeline is gone.** You left the page or reloaded. The editor never saves.
- **Split or Delete is greyed out.** There is no clip under the playhead, or
  nothing is selected.

Next: [The assistant and agents](18-assistant-and-agents.md).
