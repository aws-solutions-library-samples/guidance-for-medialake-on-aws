# Person Identity — Review-Gated

Identifies the people in a video and asks a person to confirm each one: the appearance chain runs first, then every clustered person is searched against the tenant's face collection and a typed identity review is opened per candidate, in parallel, carrying the evidence frames, the celebrity vote and the ranked matches. Every reviewer's decision is then applied through the governed routes at verificationState human_confirmed. Requires faces.suggestion_enabled; deliberately does NOT require faces.unattended_identities, because nothing here is named without a person. Also publishes the 'appearances.people' lane.

Reviews go to a queue. `review_type` defaults to `identity` (the Identity queue), `review_queue_id` (optional) picks another queue, and a team takes the work as a member of the queue.
