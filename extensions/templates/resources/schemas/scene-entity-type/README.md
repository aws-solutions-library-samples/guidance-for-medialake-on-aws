# Scene

A scene as a first-class entity — contiguous action in one place, coarser than a shot, and
the subject of the Contains Scene and Has Participant relationships.

`structure.scenes` already existed as a segment lane, which is where a scene's boundaries
belong. A lane row is not something a relationship can point at, though, so there was no
way to state that given people are in a given scene. This type is what the edges attach
to; the lane stays authoritative for the times.

The span is carried as loose entity metadata (`startTime`/`endTime`), not as a declared
field — the same choice the Interview type made, because a media offset is not a calendar
time and the `startsAt`/`endsAt` on Event are datetimes.
