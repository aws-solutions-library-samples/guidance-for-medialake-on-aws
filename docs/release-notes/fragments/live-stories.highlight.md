### Stories across live interviews

Live sources now group their interviews and monologues into stories. When a programme
returns to the same event or subject with the same people, its interviews and monologues
become parts of one story, across hours, each with its own start and end. A part joins a
story only when it shares a key person, organization or place with it and comes within 20
minutes of its last part; otherwise it starts a story of its own with a "possibly the same
story" proposal for review. Stories are never merged automatically.

A story has its own page: its parts in time order, each opening the player at its time,
its summary and its key people, organizations, topics and places. The summary is written
when the story gains parts and again when it ends, 30 minutes after its last part. The hour's
player shows each story as a band with its parts inside, interview and monologue pages link
to their story, and search finds stories. A story on another live source that looks like the
same one is proposed for review.

Interview links now open at the guest's first turn. The range bar still covers the whole
interview from the lead-in, with a "guest joins" mark, and the interview page offers both
"From the guest" and "From the start".

Upgrade `live-source-interviews` to 2.5.0. The variables `live_stories`,
`live_story_max_gap_seconds`, `live_story_idle_seconds` and `live_story_summaries` control
the grouping, the gap, the idle close and the summaries.
