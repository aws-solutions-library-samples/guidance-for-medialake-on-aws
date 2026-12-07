---
part: using
---

# Search

**You want to:** find assets — and the people, places and organisations in them — by
typing what you are looking for, narrow the results, and keep a search you will need
again.

## What search covers

Search runs over your whole library, limited to what you are allowed to see. Results
are assets, and — when your workspace's search profile looks inside media —
**moments**: a matching passage of a transcript or a shot inside a video. When the
profile indexes entities, matching people, places and organisations appear too.

How a query is answered (by keywords, by meaning, or both) is decided by a **search
profile** that an administrator publishes. You may never need to think about it; if
your workspace has more than one, you can choose (below).

## Where it is

The search bar is in the top bar of every page. Press **/** anywhere to jump into it.
Pressing Enter takes you to [the results page](app:/search), titled
*Results for* your query. You need permission to view assets to use it.

## Running a search

1. Click the bar (or press **/**) and type. Recent searches are offered below the box; use the arrow keys to pick one.
2. Press Enter.

If your profile supports it, the bar has extra tools:

- **Semantic** — a switch inside the bar. On, it matches on meaning as well as words: *a peaceful place* can find a quiet beach with no caption saying so. Flipping it re-runs the search on screen. It only appears when the profile offers semantic search.
- **@** — filters media. Type a field name or a value after @ (*@video*, *@format:mp4*) to add a filter for that field, or an entity type or entity (*@topic*, *@person:Dana Rivers*) to keep only media linked to it. It becomes a chip under the bar, and the search switches to **Assets**.
- **/** at the very start of the box — lists the commands your profile defines. A slash elsewhere in the query is just text.
- **#** — searches entities. Type # and press Enter to see entities; *#person* narrows to one entity type, and *#topic politics* ranks topics by the words after it. The search switches to **Entities**.

After @ the list shows fields and values first, then **Media linked to…** for the entity types. While you type an @ or # token, press **Tab** to complete it when one option is left. When several are left, Tab moves down the list (Shift+Tab moves up) and Enter picks the highlighted one.

A person's name typed as plain text finds the person and the media linked to them, however the
name is written: *R.T. Kessler*, *RT Kessler* and *rt kessler* are the same search.

## Choosing what to search

When entities are available, a pill at the left of the bar sets the scope:

| Scope | What you get |
|---|---|
| **All** | The default. Entities and assets, in two sections — **Entities** first, then **Assets**. Fold either section to read the other. |
| **Assets** | Assets only — a clean grid. |
| **Entities** | People, places and organisations by name. |

A # token switches the search to **Entities** and an @ token to **Assets**; remove the token and
the search returns to the profile's default. If you picked **All** in the pill yourself, it stays
on **All**. In **All**, clicking an entity card narrows the asset section to assets linked to it.

When there is more than one search profile, a picker beside the bar shows the current
one — **Default profile** follows your workspace's default. Your choice carries over
to your next search. A warning icon marks a profile that is published but has some
capabilities unavailable.

## Narrowing the results

Click the sliders button (**Open filters**) at the right of the bar. The **Filters**
dialog lists the fields your profile lets you filter on — such as asset type, format,
file size, duration, tags or storage tier (online, nearline or offline):

- **Values** — tick one or more. **Show more** reveals the rest of a long list.
- **Ranges** — set a **Min** and **Max** for numbers and dates; leave one side empty for "any".
- **Presence** — **Has a value** or **No value**, for example to find untagged assets.

Every active filter shows as a chip above the results. Click a chip's × to remove it,
or **Clear All** to remove every filter and reset the sort — the query text stays. Each change is a step in
your browser history, so the browser's back button undoes the last one, and copying
the address shares the exact filtered search.

## Reading and ordering the results

- The header gives counts per kind (assets, moments) rather than one blended total.
- **Sort** defaults to **Relevance**. **Newest First** and **Oldest First** are always offered; any field your search profile makes sortable adds an A→Z and a Z→A option.
- **Fields** and **Appearance** work as on the [Assets](12-assets.md) page. Moment cards show the fields you select too, taken from the asset the moment is in.
- **Why these results?** — shown when the ranking combined several signals — explains how the query was weighted and where matches came from.
- **Minimum relevance** — a slider shown only when semantic matching actually ran. Drag it up to hide weaker hits; it says how many are hidden. It only works with the **Relevance** sort.
- **The end of a relevance list.** A **Relevance** search lists the most relevant results — the top matches from each source, with up to a few moments per asset — so the list can end before the counts in the header. A note at the end says so. Sort by a field, or add a filter, to see other matches.

### Where entities appear together

When you select two or more entities (with `#` in the search bar or from the entity
rail), a **Together** panel appears above the results. It says how many assets and
moments hold all of them, lists the places that come up in those moments, and links
the first few moments; each link opens the asset at that moment. **How this was found**
lists the steps behind the answer.

A moment counts when every selected entity is in it: seen in it, speaking in it, or
mentioned in it (in its text, or in an interview or story it covers). Lanes that cover
the same stretch of an asset, such as an interview and its story, show as one moment.

A moment card opens its asset at the matched point, with the matched span marked, so
you do not have to find the passage again. Asset cards have the same actions as on the
Assets page, except delete. In the asset grid, Cmd/Ctrl-click or Shift-click adds
assets to the asset bin.

## Saving a search

Once you have a query, click **Save Search**, give it a name (the query is filled in
for you), and save. A saved search keeps the query, the filters and the search profile
it ran with, so running it later repeats the same search rather than the same words
under different settings. Your recent and saved searches are listed on
[your profile page](app:/me).

## Tips

- Start broad, then add filters. A filter can be removed in one click; a long query that matches nothing is harder to repair.
- If every word has to match, one unusual word can empty the results. The empty-results panel offers **Match any word** when that is the cause.
- To share a search, copy the address bar — it holds the query, filters, sort and profile.

## When it goes wrong

- **"Search is not configured yet. An administrator needs to publish a search profile before results can be returned."** No search profile is published. Retrying will not help; an administrator has to publish one — see [Platform administration](23-platform-administration.md).
- **"Something went wrong while searching. Please try again."** The search request failed. Try again; if it persists, see [Troubleshooting](24-troubleshooting.md).
- **"No results with these filters."** The filters removed every match. Use **Clear** *n* **filters**, or remove one chip.
- **"No results for …" with "Every word has to match."** Use **Match any word**.
- **"No results for …" with "Part of this search could not run."** The server reported a problem with part of the search; the panel lists what it said.
- **"Nothing to search yet."** The library is empty. Once assets are added they will appear.
- **"Semantic matching is not active yet — results will come from keyword search, and the search plan will say so."** The profile offers semantic search but it cannot run right now. Your results are keyword results.
- **"… matching moments inside these assets are not shown in this layout."** The results contained moments that this layout cannot draw. Run the search again once the page has fully loaded.
- **Save Search is greyed out.** The search profile is still loading; wait a moment. **"The search could not be saved. Please try again."** means the save request failed.
- **No Semantic switch, scope pill or profile picker.** Each appears only when your workspace offers it.
- **"Access Denied" on the results page.** You do not have permission to view assets; see [Users, teams and permissions](21-users-teams-permissions.md).
