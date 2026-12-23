### Design entity pages from widgets, columns and empty-state rules

The view builder now lists every widget, grouped and each with a small sketch of what it draws,
including three new ones: a **facts strip** (a row of up to six key facts), a **segment bar**
(when each linked entity appears on one time bar) and **tiles** (a dense grid of small
thumbnails for long relationship lists).

A page region can be laid out in one, two or three columns, or with a wide left or wide right
column, and a section can span up to three. Pages with a poster rail can now put sections side
by side as well. Designs made before this release lay out as they did.

Pages hide what has nothing to show. A metadata field with no value and a table column with no
value in any loaded row are not drawn, and a section can be set to disappear when it is empty.
Both are set per section or for the whole page, and a metadata table can show a chosen list of
fields.

You choose the columns of a relationship table. After the linked item's name, a table shows
the columns the page design lists: the kind of the linked item, any of its fields, any field
of the link, a length (the time between a start and an end), and who made the link. One column
can name several fields and shows the first that has a value, so a single **Start** column
works for a table that mixes interviews, stories and events. A start time inside an interview
plays the programme from that point. On a narrow screen each row stacks into the name and its
values instead of scrolling sideways. A relationship table no longer shows a **Linked** column
unless the design adds one.

The built-in person page lists where a person appears with a start, end, length and role, and
adds the stories the person is a key part of. The built-in organization page shows the same
columns for what features the organization.

A person's stored faces, voice and evidence moved off the page into an **Identity** tab of the
Provenance & activity panel, and load only when that tab is opened.
