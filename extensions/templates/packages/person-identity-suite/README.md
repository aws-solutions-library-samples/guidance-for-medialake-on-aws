# Person Identity Suite

Find out who is in your library. Two pipelines detect, track, cluster and name the people appearing in video and stills, publishing them as the 'appearances.people' timeline lane; a third connects those appearances to canonical person identities in the entity graph, reusing an existing person where the face matches and minting an unknown recurring identity where nobody does. The appearance pipelines read no persistent face collection and store no face vector, so they can be authorised separately from identity resolution.

The review-gated pipeline's "who is this?" reviews wait unassigned in the **Identity** queue until a member claims one; no review type or team needs to be supplied at install. An admin adds the queue's members (people or teams) under Review settings, and `review_queue_id` picks another queue.
