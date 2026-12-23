- **tenants:** Breaking API change. The tenant "feature flags" are now tenant settings. In the
  Tenants API the response and create-request field `featureFlags` becomes `settings`, the member
  `apiKeys` becomes `apiKeysEnabled`, and `PATCH /tenants/{id}/features` becomes
  `PATCH /tenants/{id}/settings`. In the Config API, `GET` and `PATCH /config/system` carry
  `tenantDefaults` (holding `apiKeysEnabled`) instead of `featureFlags`. The old names are
  refused with a 400 and are not read. The delegation capability `features` keeps its name.
- **tenants:** Every tenant setting returns to its default on upgrade, and there is no data
  migration. A tenant row stores its settings in a new `settings` map and the system defaults in
  `tenant_defaults`; values saved under the old `feature_flags` map are ignored. After upgrading,
  an operator must set again any tenant setting that is not at its default: API keys off, the
  collections quota (`collectionsMaxPerTenant`) and the tenant-wide sharing switch
  (`collectionsTenantWideGrantsEnabled`), and the Tenant Defaults page. Tenants that had turned
  API keys off have them on again until you do.
- **tenants:** A signed-in member can read their own tenant's on/off settings with
  `GET /tenants/member-settings`. The route takes no tenant id and answers for the member's active
  tenant.
- **auth:** Turning a tenant's `apiKeysEnabled` setting off now stops that tenant's API keys from
  authenticating and refuses creating or rotating a key. Listing, reading and deleting keys still
  work. The change is seen within about a minute, and an unreadable setting counts as off.
