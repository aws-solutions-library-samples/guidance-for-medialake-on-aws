# Live Source Availability

The **TAMS Webhook Pipeline**'s `availability` step, on `TamsFlowSegmentsDeleted` with
`available_from_moved`. It writes the event's `available_from` on the source timeline and
on every registered derived asset whose range lies in `[stored availableFrom, new)`,
skipping one that has its own store Source attached (that Source holds the media). It
reads nothing from the store.
