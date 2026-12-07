# Interview

Interview spans over the timeline, one marker per interview the extraction asserted.

## 1.2.0

Adds `participants`, an array of objects: each participant of the interview with `speaker_id`,
`name`, `name_on_screen` and `name_on_screen_origin` (`own_turn` when the name card was shown
during the speaker's own turn, `cross_turn` otherwise). The routed VoD interview pipeline
writes it (4.7.0 onward), so the person faces pipeline can pair a speaker's name card with a
face. The keys stay snake_case because the lane projection copies the analysis objects whole.
Additive: 1.1.0 rows stay valid. The 2.x line, which closes three vocabularies, is unchanged.
