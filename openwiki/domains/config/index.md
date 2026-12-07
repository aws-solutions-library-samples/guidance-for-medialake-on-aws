# Files

- [Config API](api.md) - Every HTTP route of the Config service, with its inputs, response and a request example, generated from the route handlers.
- [Config architecture](architecture.md) - The components of the Config service, what triggers each function, the stores it uses, and code-derived structural facts.
- [Config events](events.md) - The events the Config service publishes and consumes, their payload fields, who publishes each, and how delivery behaves.
- [Config](overview.md) - The Config service stores platform and tenant settings, manages satellite regions, and authors the search profiles that the Search service executes.
- [Config platform settings](platform-settings.md) - The system settings, collection types, onboarding state and policy, and tenant theme policy that the Config service stores, with who may read and write each.
- [Config satellite provisioning](satellite-provisioning.md) - How the satellite manager provisions, synchronizes and decommissions a satellite region, the IAM limits it runs under, and the satellite-side workers.
- [Config satellite regions](satellites.md) - How the Config API registers, lists, updates, syncs, onboards and decommissions satellite regions, the records it stores for them, and their lifecycle states.
- [Config search profile validation](search-profile-validation.md) - The publish gate that turns a search profile and the tenant's activated bindings into a status, each reason it reports, and which reasons block publication.
- [Config search profiles](search-profiles.md) - How tenants author search profiles in Config, the profile model, its lifecycle and routes, the field catalog, and the binding projection that the publish gate reads.
