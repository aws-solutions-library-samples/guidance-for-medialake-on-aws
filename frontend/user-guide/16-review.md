---
part: using
---

# Content reviews

**You want to:** ask someone to approve an asset, work through the reviews waiting
for you, leave notes on the media itself, and record a decision.

A **review** is a formal approval round on one or more assets. A person, an
automated workflow or an AI agent can request it. Every review lives in a **queue**:
either someone is named to decide it, or it waits in its queue until one of the
queue's members takes it.
Everything about reviews lives under **Review** in the rail
([app:/review](app:/review)). If the item is missing, you do not have review access
([Users, teams and permissions](21-users-teams-permissions.md)).

## Requesting a review

Reviews start from an asset ([Assets](12-assets.md)):

1. Open the asset and go to its **Comments & Reviews** tab. The Reviews section
   lists every review the asset has had.
2. Choose **Request Review**.
3. Pick a **Review type**. The type sets the default priority, the default due
   date, any checklist and the queue its reviews go to.
4. Pick a **Queue**, or leave **Default for this review type**.
5. Optionally tick **Reviewers (optional)**. With nobody ticked, the review waits in
   the queue for a member to take it; with people ticked, it goes straight to them.
6. Optionally set **Priority** (leave it for the type default), a **Due date** (left
   blank, it defaults to the type's hours after creation) and **Instructions** —
   what the reviewer should focus on.
7. To review only part of the asset, tick **Define specific segments to review**.
   What a segment is depends on the asset: a start and end time for video and
   audio, a page range for documents, and a described region for images. You can
   add up to 20 segments per asset.
8. **Request Review**.

The asset's owner is never offered as a reviewer: nobody approves their own asset.
Neither are you: whoever requests a review cannot decide it.

The new review appears in the asset's Reviews section straight away.

If an active review of the same type already exists for the asset, you are told
(**A review already exists**) and can **Create anyway** or cancel.

## Queues and filters

A **queue** is where reviews wait and who takes them. Its **members** are people and
teams; a team's members belong through the team. Every workspace has two built-in
queues: **General**, and **Identity** for *who is this?* and *same person?* reviews.
A new queue has no members, and until an administrator adds some only
administrators see it.

A **filter** is a saved view over the reviews you can see. **My Reviews** lists what
is assigned to you; administrators also have **All Reviews**. You can save your own
filters, and administrators can share filters with everyone. A filter never shows a
review you could not open anyway.

## The review list

The **Content Reviews** page is your desk.

- **Next Review** (or **Ctrl+Shift+N**, **⌘⇧N** on a Mac) takes the most urgent
  review waiting in the selected queue, or in the first queue you are a member of,
  and opens it as yours. It skips reviews you requested and ones someone else is
  working on. With nothing to take you get **No reviews pending**.
- The four tiles (**Total Reviews**, **Pending**, **Approved**, **Rejected**) count
  the whole list you are viewing, not just the rows loaded so far.
- **Queues**, on the left, are the queues you are a member of (all of them for an
  administrator). The badge is how many open reviews each holds, with how many are
  **waiting** and **overdue** underneath. **No members yet** marks a queue nobody
  staffs.
- **Filters**, below, are **My Reviews**, any shared or saved filters, and
  **Requested by me**: the reviews you asked for, where you see changes requested
  on your own work.
- In a queue, **All** / **Waiting** / **Assigned** switches between every open
  review, the ones nobody has taken, and the ones being worked on.
- In a filter, **Search reviews…** narrows the list; under **Requested by me** the
  **Type**, **Status** and **Priority** filters do too. **Load more** fetches the
  next page.

Each row shows **Content Details**, **Status**, **Priority**, **Assignees** and
**Due Date**. A review nobody has taken shows **Waiting in queue**; an overdue one is
flagged **Overdue**, one whose queue has no members **No one to pick it up**, and a
segmented review shows a chip per segment decision. Click a row to open it. **Back
to reviews** brings you back to the same queue or filter and search.

**Manage filters** beside **Filters** opens your filters. Administrators also see
**Manage queues** beside **Queues**.

**Duplicate assets**, listed under the queues for people who can edit assets, is a
different thing: it opens the page of suspected duplicate assets, with a count of
pending ones.

When the **Identity** queue is selected, **Review identity questions** opens the
identity screen (see [Identity questions](#identity-questions)).

## Reviewing in the workspace

The review opens full screen: the media in the centre, tools above it, panels to
the side. **Back to reviews** returns to the list; **Next Review** takes the next one
from the same queue.

### Taking a review

A bar under the title says who is working on the review:

- **Waiting in … for someone to take it.** Choose **Take review**. It becomes yours
  alone for the queue's claim lease (30 minutes unless the queue sets another).
- **You are working on this review until …** While the page is open, the claim
  renews by itself, and so does every note or tick you add. Choose **Give back** to
  return it to the queue for someone else. If you close the page, the claim lapses
  at the time shown and the review waits in the queue again.
- **… is working on this review until …** Someone else has it. Once their claim
  lapses, anyone in the queue can take it.

Only the person holding a review, or someone it was assigned to, can annotate and
decide it.

### Leaving notes on the media

The annotation tools depend on the media:

| Media | Tools |
|---|---|
| Video | **Timecode comment**, **Mark in-point**, **Mark out-point**, and frame regions |
| Image | **Pin**, **Rectangle**, **Circle**, **Arrow**, **Freehand** |
| Document | **Highlight text**, **Page note** |

**Inspect / pan** puts the tools away. Pick an **Annotation colour** before
drawing. When you drop a pin or draw a region, a note editor opens right next to
it: type the note, and it saves by itself (**Saving…**, then **Saved**). **Done** or
**Esc** closes it; click your own marker to reopen it. Notes are also listed in the
**Notes** panel, where each gets its own comment thread; type `@` to mention
someone. Notes can be **Resolve**d and **Reopen**ed.

Only the person holding or assigned the review can draw. Anyone else sees the
tools greyed out with the reason.

If the review is segmented, the segment rail lists the segments and new notes go
to the selected one (**New notes → …**). A note placed outside it is allowed — you
just get a warning.

### The panels

- **Details** — the review's status (for example **Approved**), who requested it,
  due date, assignees, its **Queue**, instructions, and for
  automated requests the agent, pipeline and execution that asked.
- **Notes** — every annotation and its thread.
- **Checklist** — the review type's items. Ticks save automatically.
- **History** — every revision cycle. Earlier cycles are read-only.
- **Identity** — only on identity reviews (see below).

### Deciding

On an ordinary review, the **Decision** panel offers **Approve**, **Request
Changes** and **Reject** — only the decisions the review type allows. **Decision
notes** are required for **Request Changes**. You confirm before anything is
submitted, and a decision cannot be undone.

On a segmented review you decide each segment (**Segment decision**: **Approve** or
**Reject**), and the panel previews what the whole review will finalize as —
**Approved**, **Rejected** or **Partially Approved**. Below it, **Whole-review
override** offers only **Request Changes**, for sending the whole thing back.

Other ways out:

- **Skip** — pass on it, with a reason. If you had taken it from the queue, it goes
  back there for someone else; if you were one of several people named, the others
  keep it.
- **Reassign** — hand it to someone, picked by name; your place on it goes to them.
  **Return to queue** removes everyone, so it waits for a member to take it. If the
  review changed since you opened it, you are asked to reload.
- **Move** — send it to another queue, where it waits unassigned for that queue's
  members.

The panel always shows every action. An action you cannot take on this review is
greyed out, and the reason is shown under the buttons and when you point at or tab
to them — for example **You requested this review, so someone else has to decide
it.** or **Only assigned reviewers can do this.**

### When changes are requested

If you created the review and the reviewer chose **Request Changes**, you see
**Resubmit for review** in the workspace. Resubmitting starts a new revision cycle;
the previous cycle stays in **History**. Review types can cap how many cycles are
allowed.

### Identity reviews

Some reviews come from face clustering and ask *who is this?* Instead of the
checklist you get the **Identity** panel: evidence frames, a **Suggested name**,
**Possible matches** you can **Use**, and a decision — **Name this person**, **Same
person — merge**, **Different people — keep distinct**, or **Decide later**. Keyboard
shortcuts speed this up when focus is not in a text field: `a` accepts the top
match into the form, `d` decides later, `n` skips to the next candidate, `s`
submits.

### Identity questions

Other identity work arrives as questions about people: *is this the same voice?*,
*is this face that person?*, *are these two names one person?* They have a screen
of their own ([open it](app:/review/identity)). Select the **Identity** queue and
click **Review identity questions**, or open any such question from a list.

- **Identity reviews**, on the left, lists them. Each question is its own review,
  one row each: the kind of question, its sides, its score, how long it has
  waited, who holds it, and **Retry** when a decision on it could not be applied.
  - The tabs pick whose reviews: **Mine**, **Unassigned**, **All open** (the
    default) and **Done**, each with how many it holds.
  - One filter picks a family (**Voice**, **Face**, **Name**, **Evidence**, with
    their counts) or a single kind under it. The search button finds reviews by
    the names of the people in them.
  - **By person** files the reviews under the people they name, the busiest first,
    with unnamed voices and faces last. A review about two people is filed under
    the one with more reviews and also shows, greyed, under the other, saying
    where it is filed. Click a person to close or open their group. The choice is
    kept for your next visit.
  - More reviews load as you scroll to the end of the list.
- Each side of the question is a card. A person card shows the name, other names,
  the facts on the person's card, totals, stored faces, up to two places their
  voice is heard, the assets they appear in and the records they are linked to. A
  voice or face nobody has named yet shows where it was found. If you do not have
  permission to view entities, a person card shows the name only and says so.
- **Evidence** names the asset and the time. The link opens the asset at that
  moment; the play button plays it on the screen.
- The bar at the bottom holds the decisions, each with a key (for example `M`
  **Merge**, `D` **Keep distinct**, `X` **Dismiss**). A key or a click picks a
  decision and **Enter** sends it, so one stray key cannot change a person record.
  Once a decision is picked, the bar says what it will do and that it is not sent
  yet. Some decisions ask one more thing first: which person to keep, or which
  person to link to. `J` and `K` move to the next and previous question.

## Setting up types, queues and filters

Administrators configure reviews under **Settings → Review**:

- **Review Types** ([app:/settings/review-types](app:/settings/review-types)) —
  **New Type**: name, **Default SLA (hours)**, **Default priority**, **Allowed
  decisions**, **Max revision cycles**, **Require a checklist** and its **Checklist
  items** (each can be **Required**), the **Default queue** its reviews go to, and
  an **Overdue grace (hours)**. On built-in types only active/inactive, the default
  queue and the grace can change. Deactivating a type keeps existing reviews working
  but removes it from new requests. The built-in **Identity** and **Identity merge**
  types send their reviews to the **Identity** queue.
- **Review Queues** ([app:/settings/review-queues](app:/settings/review-queues)) —
  **New Queue**: name, description, **Claim lease (minutes)** (5 to 480) and
  **Overdue grace (hours)** (0 to 720; empty uses the review type's, then 24).
  **Members** picks the people and teams who take its reviews; members are told
  when a review arrives with nobody named. Built-in queues keep their names and
  cannot be deleted; a queue that still holds open reviews cannot be deleted
  either, so move them first. Changing members changes no review: work someone has
  already taken stays with them.
- **Review Filters** ([app:/settings/review-filters](app:/settings/review-filters))
  — open to everyone: **New filter** with a name, which queues, review types,
  priorities and statuses to match, and who it is **Assigned to** (**Anyone**,
  **Me**, or **Nobody (waiting in a queue)**). Administrators choose **Everyone**
  under **Who sees it** to share one.

The **overdue grace** is the time between a review's due date and its timeout
action: a review due at noon with 24 hours of grace is flagged **Overdue** at noon
and times out at noon the next day. If it is overdue and its queue has no members,
whoever requested it is told nobody can pick it up.

See also [Workspace settings](22-workspace-settings.md).

## When it goes wrong

- **Approve and Request Changes are greyed out.** Either **Complete the required
  checklist items first.**, or the reason under the buttons says why you cannot
  decide this review (you requested it, you own the asset, or you are not
  assigned). Request Changes also needs decision notes.
- **"This review was already decided. Refreshing."** Someone else decided it while
  you had it open. The workspace stays on the review and shows their decision.
- **"Couldn't submit the decision. Your notes are kept, so you can try again."**
  A temporary failure. Try again.
- **Request Review says no eligible reviewers.** Everyone left is the asset's
  owner or you. Leave reviewers empty to send the review to its queue instead. If it
  says **Couldn't load the list of people you can assign.**, the people list is
  temporarily unavailable.
- **"Couldn't load reviews."** The list failed to load. Choose **Retry**.
- **There is no segment option.** **Segment definition isn't available for this
  asset type** — segments exist for video, audio, documents and images only.
- **A queue badge shows "—".** The count is temporarily unavailable; the queue
  itself still opens.
- **Comments are read-only.** **This review is closed** — a decided review is
  frozen.
- **Next Review does nothing but a message.** Nothing in the queue is waiting for
  you to take, or (**You are not a member of any queue…**) you are in no queue;
  an administrator adds you under Review Queues.
- **"Someone else took this review first."** Two people chose Take review at the
  same moment; only one gets it.
- **"Your hold on this review lapsed."** The claim expired, for example after the
  computer slept. Take it again if it is still waiting.
- **A queue shows No members yet.** Only administrators see its reviews and nobody
  is told when one arrives. An administrator adds members under Review Queues.
- **"Review not found".** It was removed, or the link is wrong. **Back to
  Reviews** returns to the list.
- **"You don't have access to this review".** It exists, but you are not a
  participant. Ask the person who requested it to add you.
- **You cannot see Review Types or Review Queues in Settings.** They need review
  administration permission. Review Filters are open to everyone.

Next: [Video editor](17-video-editor.md).
