# Interview

Interview spans over the timeline, one marker per interview the extraction asserted.

## Participants

`participants` is a named field: an array of objects, one per voice in the interview, as the
partition wrote them. Each carries `speaker_id`, `name`, `role` and `affiliation` as stated, and,
when a name card was read, `name_on_screen` and `name_on_screen_origin` (`own_turn` when the card
was shown during the speaker's own turn, `cross_turn` otherwise). The routed VoD interview
pipeline writes it, and the person faces pipeline reads it back to pair a speaker's name card
with a face. The keys stay snake_case because the lane projection copies the analysis objects
whole. The lower-thirds, Pegasus and transcript variants declare the same field.
