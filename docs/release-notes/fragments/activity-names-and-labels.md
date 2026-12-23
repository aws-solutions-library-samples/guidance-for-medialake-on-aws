- **activity:** The Activity log now names people by their display name, with their user id
  beside it, instead of by email address. A person's name comes from their given and family
  name; a user who signed in before this release shows the new name after their next sign-in.
- **activity:** Collection changes, pipeline deploys and every service's tenant erasure
  confirmation now list with their action, resource and severity. Erasure confirmations are
  `critical`.
- **audit:** When a tenant is deleted, the record of who deleted it is kept (by user id, with no
  name or email) instead of being erased with the tenant's other activity.
- **activity:** Two events now use the `error` severity: a refused audit search role
  (`FgacDenial`) and a search index mapping that drifted from its declaration.
