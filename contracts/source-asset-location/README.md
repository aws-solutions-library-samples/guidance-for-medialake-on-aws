# Source asset location contract

The location of an asset that names a **source** in a connector's store rather than
bytes in a bucket — the hand-off between a live-source connector's asset registration
(`POST /assets`) and Media Lake delivery (the asset read, `POST /assets/{id}/resolve`
and the `media/tams/*` TAMS read surface). It is the same contract for every connector type
that declares the `sources` capability; nothing in it names a particular store.

- `provider` is `source`: the **kind** of location, never a connector type. (`s3`
  remains the object kind.)
- `uri` is durable identity: `source://{store}/{sourceRef}`. Registering the same uri
  again resolves to the same asset. `store` is a token the connector chooses to name
  the store the source lives in (a host name, say) so identical refs in two stores
  never collide and a connector re-created for the same store adopts its predecessor's
  assets. `sourceRef` is the ref the connector's sources API and read route use.
- `locator.sourceRef` names the source the platform routes reads to and equals the
  uri's. Every other locator key is an opaque **resolution hint** the connector needs to
  read the source (an API endpoint, a flow or track id); the platform stores it
  unchanged, never interprets it, and a re-registration may replace it. A hint is never
  identity.
- The locator never stores a token, client secret, credential, or media-object URL. The
  platform refuses a key naming one (`secret`, `token`, `password`, `credential`) and a
  value that is a storage URL.
- `storageStatus` is `available`; a source is playable the moment it is registered.
- A **derived** asset (a range cut from a source asset) may hold one such location of its
  own: the connector registers `derivedFrom` together with a `provider: source`
  `storageLocation` in the same store, once it has copied the cut into the store. The
  cut's `sourceRef` then names its own source; its derivation still says which range of
  which source asset it is.

- A **rendition location** names one component of one of the source's renditions:
  `source://{store}/{sourceRef}/renditions/{rTok}` when the component's external id is
  the rendition's, else `source://{store}/{sourceRef}/renditions/{rTok}/{cTok}`. It is
  **never an identity**: `POST /assets` refuses it, no identity pointer (`LOCPTR`) is
  written for it, and only the renditions route (`PUT /assets/{id}/source-renditions`)
  writes it. The locator carries `externalId` (and, for the two-token form,
  `componentExternalId`); each token is that id when it matches the token rule, else
  `x-` and the first 32 hex characters of its SHA-256. JSON Schema cannot hash, so the
  asset side checks the tokens.
- A derived asset's own store Source, once attached as its rendition, has the
  rendition external id of its locator `flowId`: the derived asset's own root flow, not
  the origin's.

Every uri token and `sourceRef` are lower-case RFC 3986 unreserved characters
(`[a-z0-9._~-]`), at most 128 each — the connectors domain's `sourceRef` rule.

Fixtures: `source-asset-location.valid.json` (the identity form),
`source-asset-location.rendition.valid.json` (one token),
`source-asset-location.rendition-component.valid.json` (two tokens) and
`source-asset-location.rendition.invalid.json` (a rendition location without `externalId`).

The contract is open-content so a connector can add optional hints without breaking an
older reader. Changing a required field requires coordinating both the registration and
delivery consumers and updating `contracts/consumers.json`.

The platform-side validator is `backend/src/assets/domain/source_location.py`; each
connector's choice of `store`, `sourceRef` and hints lives inside its own package (TAMS:
`extensions/connectors/tams/1.0.0/src/source_location.py`).
