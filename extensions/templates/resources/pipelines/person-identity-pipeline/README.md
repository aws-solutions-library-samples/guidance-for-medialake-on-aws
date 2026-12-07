# Person Identity — Video

Identifies the people in a video and connects them to the entity graph: the appearance chain runs first, then each clustered person is searched against the tenant's face collection and resolved — reusing the existing identity where the match is strong enough, minting an unknown recurring identity where nobody matches, and attaching the face where the deployment enabled enrollment. Requires faces.suggestion_enabled, and faces.unattended_identities for either review mode this version offers. Also publishes the 'appearances.people' lane.

From 1.3.10 the pipeline honours the tenant face switch: `face-cluster` 1.2.0 opens its per-run collection through the entities domain (registered for teardown) and clusters nothing for a tenant at `off`; `face-suggest` 1.2.0 and `face-resolve` 1.2.0 skip below `persistent`, and keep-distinct decisions apply only between the clusters of one run. Tenants that run it are set to `persistent` before the upgrade.
