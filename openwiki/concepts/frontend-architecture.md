---
type: Platform Concept
title: Frontend Architecture (Observed State)
description: The frontend is a React 19 / TypeScript 5.9 SPA built with Vite 7 and Tailwind 4.
status: stable
generated: { by: "kiro", at: "2026-12-22T03:16:50.777Z" }
verified:
  - by: process:validate-okf
    at: 2026-09-02T00:00:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-06T21:36:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-07T20:01:32+00:00
  - by: agent/kiro
    at: 2026-09-16T19:40:00+00:00
  - by: agent/kiro
    at: 2026-09-25T19:40:00+00:00
  - by: openwiki/0.7.1
    at: 2026-12-22T03:16:50.777Z
sources:
  - id: frontend-package-json
    title: frontend/package.json
    resource: ../../frontend/package.json
  - id: frontend-src
    title: frontend/src
    resource: ../../frontend/src
  - id: frontend-src-shared-api-apiclient-ts
    title: frontend/src/shared/api/apiClient.ts
    resource: ../../frontend/src/shared/api/apiClient.ts
  - id: frontend-src-shared-realtime
    title: frontend/src/shared/realtime
    resource: ../../frontend/src/shared/realtime
  - id: openwiki-source-9a31594fcc38f954568fc1c0
    resource: repo://backend/src/websocket_transport/ws/subscribe.py
  - id: openwiki-source-3981a8139b6523a6ab0cdeb4
    resource: repo://frontend/src/features/asset-bin/api/runGroups.ts
  - id: openwiki-source-1c147d6cb7cd0f0c0fd92693
    resource: repo://frontend/src/features/asset-bin/components/AssetBinPanel.tsx
  - id: openwiki-source-d5302d61ef5a41272c2fd73c
    resource: repo://frontend/src/features/asset-bin/store/assetBinStore.ts
  - id: openwiki-source-d0a3397f5d6fb15a6a342c06
    resource: repo://frontend/src/features/asset-detail/api/entities.ts
  - id: openwiki-source-3acf7a2178bbeb1d509b8d2d
    resource: repo://frontend/src/features/asset-detail/api/segment-write.ts
  - id: openwiki-source-a246722daedc15e382c5a7c0
    resource: repo://frontend/src/features/asset-detail/api/segments.ts
  - id: openwiki-source-c91b35fa1e4cf8d8a55fd27c
    resource: repo://frontend/src/features/asset-detail/components/AssetDetailInitialLoad.tsx
  - id: openwiki-source-d2228e519adbba76a332bab7
    resource: repo://frontend/src/features/asset-detail/components/AssetDetailPage.tsx
  - id: openwiki-source-14881bc10455640aabaf63b2
    resource: repo://frontend/src/features/asset-detail/components/layout/AssetDetailLayout.tsx
  - id: openwiki-source-330eb8a4ba585cc0a2cbf180
    resource: repo://frontend/src/features/asset-detail/components/metadata/versionProvenance.ts
  - id: openwiki-source-e086ee05ef0a9ccf58fef36c
    resource: repo://frontend/src/features/asset-detail/components/metadata/VersionProvenanceDetails.tsx
  - id: openwiki-source-0a825a0b5ca33077283ad6fc
    resource: repo://frontend/src/features/asset-detail/components/panels/asset-metadata/AssetMetadataTab.tsx
  - id: openwiki-source-e1d646941deb3a48d7272d02
    resource: repo://frontend/src/features/asset-detail/components/panels/asset-metadata/metadata-model.ts
  - id: openwiki-source-689d58fdb63c176e1ae045e0
    resource: repo://frontend/src/features/asset-detail/components/panels/asset-metadata/NamespaceCard.tsx
  - id: openwiki-source-51b65996658f847eff0c66e7
    resource: repo://frontend/src/features/asset-detail/components/panels/asset-metadata/VersionHistoryPanel.tsx
  - id: openwiki-source-10fdc977fd8e6dcdf9f96492
    resource: repo://frontend/src/features/asset-detail/components/panels/comments/CommentsReviewsTab.tsx
  - id: openwiki-source-267cf25db0e1a5d4f35016a0
    resource: repo://frontend/src/features/asset-detail/components/panels/entities/AssetPeopleSection.tsx
  - id: openwiki-source-7144d0147b4503b918538923
    resource: repo://frontend/src/features/asset-detail/components/panels/entities/EntitiesTab.tsx
  - id: openwiki-source-98cb25cf0245b6221399ef39
    resource: repo://frontend/src/features/asset-detail/components/panels/LeftObjectPanel.tsx
  - id: openwiki-source-9deac6719523c3277d703c21
    resource: repo://frontend/src/features/asset-detail/components/panels/RightMetadataPanel.tsx
  - id: openwiki-source-77e81df25e03568de678a297
    resource: repo://frontend/src/features/asset-detail/components/panels/segment-metadata/MarkerEditor.tsx
  - id: openwiki-source-082ad53b622fb8ec740ae84f
    resource: repo://frontend/src/features/asset-detail/components/panels/segment-metadata/segment-model.ts
  - id: openwiki-source-45d586cf5e61108059c60af8
    resource: repo://frontend/src/features/asset-detail/components/panels/segment-metadata/SegmentMetadataTab.tsx
  - id: openwiki-source-b7b94f562304ec5fb0350a9a
    resource: repo://frontend/src/features/asset-detail/components/panels/segment-metadata/SegmentVersionPanel.tsx
  - id: openwiki-source-452d1e63db4f01a6ae748a71
    resource: repo://frontend/src/features/asset-detail/components/panels/segment-metadata/useMarkerEditorSession.ts
  - id: openwiki-source-5ecb2dc312a1b9e0a830bbd6
    resource: repo://frontend/src/features/asset-detail/components/panels/segment-metadata/useSegmentSources.ts
  - id: openwiki-source-28d140f2aeaf142273335b3c
    resource: repo://frontend/src/features/asset-detail/components/players/video/MarkerTimeline.tsx
  - id: openwiki-source-db90c784ae7e1501063444e5
    resource: repo://frontend/src/features/asset-detail/components/players/video/OmakaseVideoPlayer.tsx
  - id: openwiki-source-1f8f82ee0e2c749b1bd616ea
    resource: repo://frontend/src/features/asset-detail/context/SegmentEditorGuardContext.tsx
  - id: openwiki-source-6cc0a26a27903ff0bc6d75bd
    resource: repo://frontend/src/features/asset-detail/hooks/useAssetDetailTabSearchSync.ts
  - id: openwiki-source-50b5cc0c5454746358a86cb7
    resource: repo://frontend/src/features/asset-detail/hooks/useResponsiveLayout.ts
  - id: openwiki-source-1a2cb931670c86b458552ff4
    resource: repo://frontend/src/features/asset-detail/store/assetDetailStore.ts
  - id: openwiki-source-1c0c3291c723c6fdfec6eba6
    resource: repo://frontend/src/features/comments/api/useCommentsLive.ts
  - id: openwiki-source-60ffd6d47f563448e187f1f4
    resource: repo://frontend/src/features/config/components/TenantSwitcher.tsx
  - id: openwiki-source-14b0ecf51fe0eca181ccb36e
    resource: repo://frontend/src/features/config/hooks/useTenantSwitch.ts
  - id: openwiki-source-df4dca04568a84fbdbbbc1cf
    resource: repo://frontend/src/features/entities/api/index.ts
  - id: openwiki-source-5006cb55e9f547e2ae3d42c9
    resource: repo://frontend/src/features/entities/components/EntityListCard.tsx
  - id: openwiki-source-397fefadb86a4efd8658bdca
    resource: repo://frontend/src/features/entities/components/EntityToolbar.tsx
  - id: openwiki-source-cde696f6fea4b2bf1507412b
    resource: repo://frontend/src/features/entities/components/EntityTypeGroups.tsx
  - id: openwiki-source-d04541dcd2aed957e619c492
    resource: repo://frontend/src/features/entities/components/PresentationCard.tsx
  - id: openwiki-source-9bf25ce7eb7512bc045e4da0
    resource: repo://frontend/src/features/entities/model/entityGroups.ts
  - id: openwiki-source-e3eb0705699af1595969bd25
    resource: repo://frontend/src/features/entities/pages/EntitiesPage.tsx
  - id: openwiki-source-c6efd73e0496d8f0a91b213f
    resource: repo://frontend/src/features/entities/store/entitiesStore.ts
  - id: openwiki-source-5bab10faea8bc98b89a75b5e
    resource: repo://frontend/src/features/entities/store/entitySelectionStore.ts
  - id: openwiki-source-0d2538d8338f1e93a7dc9674
    resource: repo://frontend/src/features/entities/view-renderer/FeatureMediaPlayer.tsx
  - id: openwiki-source-b6164683465c4f30376b69f5
    resource: repo://frontend/src/features/entities/view-renderer/KeyArt.tsx
  - id: openwiki-source-81088d6e231e3039431fb1f1
    resource: repo://frontend/src/features/entities/view-renderer/sectionSkeletons.ts
  - id: openwiki-source-507e7fb98b9de43849c89691
    resource: repo://frontend/src/features/entities/view-renderer/StackedHeader.tsx
  - id: openwiki-source-f9c82f2c47f60816c96954f6
    resource: repo://frontend/src/features/entities/view-renderer/useInView.ts
  - id: openwiki-source-c8e9df5d197e5634545ca988
    resource: repo://frontend/src/features/notifications/hooks/useWebSocketNotifications.ts
  - id: openwiki-source-5b27e00ab086196e262cea42
    resource: repo://frontend/src/features/pipelines/components/pipeline-columns.tsx
  - id: openwiki-source-4392dc20b272612b6039a8f1
    resource: repo://frontend/src/features/pipelines/components/PipelineList.tsx
  - id: openwiki-source-3b056320e060a9ea4c127e42
    resource: repo://frontend/src/features/search/components/ContentResultList.tsx
  - id: openwiki-source-5c2dd1b86c962cd2e1a1767f
    resource: repo://frontend/src/features/search/lens/EntityRail.tsx
  - id: openwiki-source-346763be0465cc2620e28942
    resource: repo://frontend/src/features/spaces/components/Launcher.tsx
  - id: openwiki-source-01212c7d4288b9cc0fcc36c9
    resource: repo://frontend/src/features/spaces/components/ProfileButton.tsx
  - id: openwiki-source-20fa29eb7822a8f754667da3
    resource: repo://frontend/src/features/spaces/components/ShellTopBar.tsx
  - id: openwiki-source-97762d0b8c8b01330eee94a6
    resource: repo://frontend/src/features/templates/api/updateAvailability.ts
  - id: openwiki-source-e2cab1de163ef260fb7fb222
    resource: repo://frontend/src/shared/components/assets/AssetShowcase.tsx
  - id: openwiki-source-2302336e618bc16e5aacc349
    resource: repo://frontend/src/shared/components/cards/actions/useEntityCardActions.tsx
  - id: openwiki-source-6ff03b493c7b9c3111c17381
    resource: repo://frontend/src/shared/components/cards/AppearanceDropdown.tsx
  - id: openwiki-source-805be2c1afb4d81921286e34
    resource: repo://frontend/src/shared/components/cards/families/AssetCard.tsx
  - id: openwiki-source-e99ff630985f3db2c2880e7f
    resource: repo://frontend/src/shared/components/cards/grid/useRangeSelection.ts
  - id: openwiki-source-6c12cdccaff3659409569bd2
    resource: repo://frontend/src/shared/components/cards/grid/VirtualCardGrid.tsx
  - id: openwiki-source-a8e30373d351371051c1c78b
    resource: repo://frontend/src/shared/components/cards/grid/VirtualCardList.tsx
  - id: openwiki-source-78f78909ab09770ac5b0af2d
    resource: repo://frontend/src/shared/components/cards/primitives/CardRoot.tsx
  - id: openwiki-source-2c1e638ab38ffa9e82e17bb1
    resource: repo://frontend/src/shared/components/layout/AppScrollContext.tsx
  - id: openwiki-source-89ec5010b2ef243d413e65f1
    resource: repo://frontend/src/shared/components/layout/console/ConsoleTopBar.tsx
  - id: openwiki-source-80754dae4e61f9cc4c17dfbb
    resource: repo://frontend/src/shared/components/layout/ConsoleFrame.tsx
  - id: openwiki-source-40b88fcde54648482b08c4e5
    resource: repo://frontend/src/shared/components/panel/PanelCollectionRow.tsx
  - id: openwiki-source-cdbffc83b7e214b6792f92b2
    resource: repo://frontend/src/shared/components/SidePanel/SidePanel.tsx
  - id: openwiki-source-77e25da4b1d8c0afdb0751eb
    resource: repo://frontend/src/shared/components/ui/ActorLabel.tsx
  - id: openwiki-source-bf7aca6d2f08c99b0ca5699e
    resource: repo://frontend/src/shared/components/ui/data-grid/components/SortableColumnList.tsx
  - id: openwiki-source-10f71a195b7cd11c4e5ac107
    resource: repo://frontend/src/shared/components/ui/primitives/SpaceTile.tsx
  - id: openwiki-source-c48983afbf1dac37b317851e
    resource: repo://frontend/src/shared/player/inPlayerControls.ts
  - id: openwiki-source-447557380ea4f4e81fb4e330
    resource: repo://frontend/src/shared/player/playbackSpan.ts
  - id: openwiki-source-ce1df401d3a0c92bc171452a
    resource: repo://frontend/src/shared/player/useOmakasePlayer.ts
  - id: openwiki-source-e387dfcb21cd3ddedaec7f63
    resource: repo://frontend/src/shared/realtime/useRealtimeChannel.ts
  - id: openwiki-source-440bf6802d4a5f1ba4cadb33
    resource: repo://frontend/src/stores/cardPreferencesStore.ts
  - id: openwiki-source-fd85446b29a7298a6763e988
    resource: repo://infra/constructs/edge/websocket_api.py
id: concept-frontend-architecture
owners:
- media-platform
relationships:
- type: relates_to
  target: domain-websocket-transport
  evidence: extracted
provenance:
  extracted:
  - package.json declares React ^19, TypeScript ^5.9.3, Vite ^7.2.7, Tailwind ^4.3, React Aria Components
    ^1.19, TanStack Router ^1.144, TanStack Query ^5.90, Zustand ^5, Ky ^1.14, i18next ^25.6 and CASL
    ^6.7.
  - frontend/src/features contains 38 immediate feature directories.
  - shared/api/apiClient.ts creates a Ky client with prefixUrl, but production code also uses raw fetch
    for runtime config, auth/token flows, media/range reads, map styles/tiles, chat transport and logging.
  - Direct react-aria-components imports exist outside the primitive barrel in node-columns, data-grid
    RAC body and toast components.
  inferred: []
---

# Frontend Architecture (Observed State)

The frontend is a React 19 / TypeScript 5.9 SPA built with Vite 7 and Tailwind 4. It uses TanStack
Router and Query, Zustand, Ky, i18next, CASL and React Aria Components. There are 38 immediate
feature directories under `src/features/`.

## HTTP access

The main API abstraction is the Ky client in `shared/api/apiClient.ts` (`prefixUrl` based). This is
not the only network path. Raw `fetch` is used in production code for cases including:

- loading `/aws-exports.json`;
- Cognito/token and chat transport flows;
- media range/probe/playback reads;
- map styles/tiles;
- selected logger/remote endpoint behavior.

Therefore “no raw fetch” is a desired convention with intentional/current exceptions, not a true
inventory statement.

## UI primitives

Most shared UI is routed through project primitives/design-system exports. Direct
`react-aria-components` imports also exist outside the primitive directory in data-grid, toast and
node-settings code. Review those individually before calling them violations: some implement the
primitive layer or need unstable APIs.

## Routing, state and realtime

- `routeTree.gen.ts` is generated for TanStack file routing.
- Zustand stores live under `src/stores/`.
- `src/shared/realtime/` contains connection/channel controllers for WebSocket subscriptions.

Coding standards such as EN/FR synchronization, semantic tokens and project logging should remain
in agent guidance/lint rules; this concept records current architecture rather than asserting
perfect compliance.

## Pattern anatomy — data layer

### The Ky client (`shared/api/apiClient.ts`)

Singleton created via `ky.create({prefixUrl: baseUrl, ...})` with: automatic access-token
injection from the auth provider, **401 → token refresh → retry** (refresh failure triggers
sign-out), exponential-backoff retry, 30 s default timeout, and authoritative HTTP-status
stamping on errors — added specifically because a missing status defeated 4xx retry suppression
and caused 403/404 retry storms (the N-2 incident is cited in-code).

### Generated cross-language error contract

`errorCodes.ts` is **generated from the backend's** `exceptions.py` + `http_exceptions.py` by
`scripts/generate-error-codes.py`, with a `--check` mode for CI drift detection. Error
normalization (`errors.ts`) maps status→code conservatively (401 → `UNAUTHORIZED`, never guessing
causes like `INVALID_TOKEN` from a status) and carries `correlationId` end-to-end.

### The resource-hook factory (`createResourceHooks`)

One call generates the full six-hook surface per resource — `useList`, `useInfiniteList`,
`useDetail`, `useCreate`, `useUpdate`, `useDelete` — with query-key factory integration and
optimistic mutations that snapshot `previous`/`previousLists` for rollback.

### Pagination contract

Every list endpoint answers `{items, pagination: {nextCursor, hasMore, pageSize}}` (the backend's
shared `paginated_response`/cursor utilities); `useCursorPages` exists to read a cursor list **to
the end, once** — closing a named bug class of hand-rolled first-page-only hooks.

### Measured adoption

- `createResourceHooks`: **33 feature files** — the dominant pattern.
- `createFlexibleActionMutation`: 13 feature files (non-CRUD actions).
- `createBatchOperation`: adopted via the shared data-grid `BulkActionBar`, not features directly.
- `createNestedResourceHooks`, `createSearchHook`: deleted on 2026-12-22. They had no production
  call site.
- `useCursorPages`: 3 feature files.

## Pattern anatomy — UI system

### Component supply chain

`config/design-system.ts` is the **barrel** (54 exports) re-exporting from
`shared/components/ui/primitives/` — **37 TypeScript modules** (35 TSX components plus the
barrel and select utility); 25 directly import/wrap React Aria Components, while system primitives
such as Surface, Spinner, Badge, Skeleton and Toast do not import RAC directly.
Known direct `react-aria-components` imports outside the barrel (toast internals, data-grid RAC
body, node-columns) remain the documented exceptions.

### Surface/glass system

`config/surface.ts` `surfaceClasses(variant, ...)` is the one glass/solid class generator
(variants incl. `card`, `input`, `raised`); every variant is a **full Tailwind literal** in the
file because class strings cannot be composed dynamically under Tailwind's scanner. Theme tokens
live in `theme-tokens.ts`/`theme-presets.ts` with **33 theme presets** (light/dark × glass/solid
handled by the resolver in `theme-resolver.ts`).

### i18n

Two locales (`en`, `fr`), **24 namespaces each** (per-feature JSON). Parity is **test-enforced**:
`i18n/__tests__/i18n.test.ts` walks every namespace comparing key sets against the reference
locale (plus empty-value, plural-form and interpolation-mismatch checks seen in the sync
validator) — EN/FR sync is CI-checked, not convention.

### Authorization (CASL)

`authorization/ability.ts` builds a `createMongoAbility` from the **same JWT `custom:permissions`
claims the backend authorizer enforces**, explicitly mirroring the server's platform carve-out
(`custom_authorizer/permissions.py::permission_granted`) so UI affordances and API decisions
cannot diverge in vocabulary. Surface: `createAbilityFor(user)` / `updateAbility`,
`checkPermission`/`throwUnlessCan`, subject-type detection, plus components/hooks for gating.
Frontend checks remain UX-only — the server decision is authoritative.

## Pattern anatomy — state & realtime

### Global state is deliberately small

Client UI state stays in selector-only Zustand stores while server state lives in TanStack Query
(see the data-layer section above). Raw stores are not exported. Card selection is deliberately resource-scoped: the shared
`selectionStore` owns asset IDs, while the feature-local `entitySelectionStore` owns entity IDs
and its own range anchor. Neither is persisted; explicit selection controllers opt virtual
grids/lists into modifier selection, so nonselecting cards never write into either domain's state.
Both selections feed the same browser-local **Bin** (`features/asset-bin`): every id newly added
to either selection is appended once as a platform reference — an `asset`, an `asset_segment`
(from a search moment) or an `entity` — keyed by its canonical ref key (`ASSET#…`, `ASEG#…`,
`ENTITY#…`, so an asset and an entity sharing an id are two items), and deselecting, filtering,
reconciling or leaving the page never removes a bin item. The entities page therefore renders no
selection action bar; multi-select hands off to the Bin exactly as the asset showcase does. The
Bin persists per user and tenant under `medialake-bin-items`, keeps an entry only when its ref
parses and its stored key is the key that ref produces, and gates its actions by kind: collection
quick-add takes only assets and segments (disabled when the target holds neither), editor drag
only video assets and their time segments; pipeline launch asks `POST pipelines/runnable` with the
items as subjects and launches the server's `compatibleSubjectKeys` subset through
`POST pipelines/run-groups`, stating how many items are excluded before the launch control.
The store persists only the items and favourite collections. The Activity side's pipeline runs
come from the server (`useRunGroupList` over `GET pipelines/run-groups`), so they are the same on
every device; a profile saved with the old browser run list still loads.

### Live resilience is a pure state machine (`liveConnectionController.ts`)

The "framework-free brain" of live surfaces (list, canvas, asset tab): statuses
`connecting | live | paused | reconnecting`, with the governing principle **never block on the
socket** — on loss, degrade to periodic refetch and show a "live paused — retrying" affordance;
consecutive failed attempts drive backoff; only a confirmed reconnect restores live mode, followed
by a resync from the server's `initialState`. Pure and unit-tested without a socket or React; the
hook layer wires timers + the query client.

### Generalized channel subscription (`useRealtimeChannel.ts`)

Any feature subscribes to a **typed, tenant-scoped channel** `{domain}:{scope}:{id}` and receives
frames published via the backend's `RealtimePublishRequested` envelope — **without owning a
socket**. This is the client half of the websocket_transport service's fan-out (see
`service-websocket-transport`): one shared connection, per-channel subscribe authorization on the
server's `$default` hooks, and per-user channels like `dashboard:user:{id}` carrying
invalidation-grade payloads only.

Subscriptions are reference-counted per channel. When the last subscriber releases a channel the
server `unsubscribe` is not sent at once: it is scheduled after `UNSUBSCRIBE_GRACE_MS` (1.5 s) and
cancelled if the channel is re-acquired first, in which case the server never dropped the
subscription and the new subscriber does not resync. Only an `unsubscribe` that actually goes out
marks the channel as having a gap, so the next subscriber resyncs. The reason is ordering: every
frame on the socket is a separate invocation of the `$default` route Lambda, and the server's
`unsubscribe` removes the subscription outright, so an `unsubscribe` sent just before a `subscribe`
for the same channel (one surface replacing another in a single route change) could be applied
last and leave the new subscriber silent.

## Node settings panel and version deck

The node settings panel (`features/workflow-canvas/components/node-panel/`) replaces
`NodeSettingsBody.tsx`. Pipeline-state slots render in the panel's
`SettingsTab.tsx` (`NodeStateSection`), and `panelCommit.ts` writes or removes a node's
`state_documents` when its version declares `state.pipeline` slots. The asset detail page
shows the version deck (play, download, view and restore by `versionId`) beside the
renditions and live playback.

## Feature areas

The feature directories under `frontend/src/features/` cover these surfaces:

- **Entities** (`features/entities`): entity cards, the entity page on the Omakase player,
  location editing with map search and key art, designed-view identity surfaces and the faces
  panel. The UI carries the `person` entity type, entities-panel grouping, relationship display
  names, the participant↔asset link and entity-asset **seek** (jump to an entity's moments in the
  player).
- **Workflow canvas** (`features/workflow-canvas`): node settings and version-range pickers with
  release notes and change-kind labels.
- **Prompts** (`features/prompts`): the prompt editor on `prompt_ref`, with an executions view and
  binding validation.
- **Help** (`features/help`): in-app help linking the end-user guide (`frontend/user-guide/`).
- **Platform** (`features/platform`): face-index management, per-domain observability and the
  S3 Vectors service console.
- **Chat assistant** (`features/chat`): streams the AG-UI event protocol from the interface
  agent; reloaded history restores tool and media frames.
- **Executions hub** (`features/pipelines`): filter facets from
  `GET /pipelines/executions/facets`; a failed execution shows its error class.
- **Preset library** (`features/presets`): a cross-node library with `mine|shared|all` scope,
  facets, sunset badges, tombstone/restore and bulk upgrade of stale instances.
- **Search** (`features/search`): intent-router diagnostics and profile-aware fusion.
- **Notification center** (`features/notifications`): compact layout, dismiss and mark-as-read.
- **Asset detail**: Office/PDF rendering in the player, web-editor thumbnails, editor keyboard
  shortcuts (`features/video-editor`) and confirmation for destructive actions (confirm store).
- **S3 connector page** (`features/connectors`).
- **Realtime**: `shared/realtime/useRealtimeChannel` is the generalized channel hook: it
  resubscribes and resyncs on open, unsubscribes on unmount, and forwards a frame only when its
  `type` is subscribed and its `channel` (when present) equals the hook's channel.

## Spaces, frames and the shell bar

`AppLayout` (`shared/components/layout/AppLayout.tsx`) renders one of three frames inside `AppShell`, chosen by `frameFor` (`features/spaces/paths.ts`) and keyed by the tenant, so a tenant switch remounts it. The switch itself (`useTenantSwitch`) drains work bound to the old tenant, changes the active tenant, refreshes the token, then calls `resetQueries`: fetches still running under the old token are cancelled, every query is emptied, and the queries on screen refetch under the new token, so a reader that was already mounted shows the new tenant's data and no cached answer of the old tenant is kept. Every path under `/s/` gets the Space frame (`SpaceFrame`). `/spaces`, `/me`, `/me/agents`, `/help`, `/chat/<id>`, `/interrupts/<id>` and the two OAuth callbacks get the shell bar alone (`ShellFrame`). Every other path gets Console's frame.

`ConsoleGate` renders Console's frame (`ConsoleFrame`, inside `ShellChrome`) only for a user who holds `spaces.console:open`; anyone else sees the "no access" screen under the shell bar alone. `/` follows the landing rule (`useLanding`, `features/spaces/openable.ts`): it shows Console's home, redirects to a Space or the launcher, or shows the "no Spaces assigned" screen. Console holds the Space id `console` for the API client while it is open and is remembered as the last-used Space; `rememberLastSpace` (`features/spaces/preferences.ts`) updates the cached value at once and writes the preference in the background. The launcher is at `/spaces` (`routes/_layout/spaces.tsx`, `Launcher`): a centred greeting, one panel of vertical `SpaceTile`s (72 px square, one-hue gradient made from the Space's `--tile-*` token with `color-mix`), and the four newest recent sessions (`LauncherSessionRow`, `shortTime`), saved places and Agents chats in one list (`useSessions`, `mergeSessions`, `features/spaces/sessions.ts`), with an "All sessions (N)" link to `/spaces?view=sessions`; the place recorder (`usePlaceRecorder`, called by `AppLayout`) is the only writer of the shell's `where:<spaceId>` items (`features/spaces/places.ts`), and a stored row is checked on every read; its wrapper centres the block between the bar and the window's bottom with auto margins (`my-auto`); when the block is taller than the window it starts at the top and scrolls, and below the `lg` breakpoint it keeps 72 px above and below (`py-[4.5rem]`) clear of the floating buttons. The profile is a floating button fixed at the bottom left (`ProfileButton`); its menu lists the tenants when the user has more than one. `LeftMenuSidebar` has no avatar block and no brand: the bar draws the brand once.

The shell bar (`ShellTopBar`) has no background, border or shadow on every page; it sits above the area in the flow, so no content scrolls under it. The bar is 48 px tall (`SHELL_TOP_BAR_HEIGHT`). At the left it has the Media Lake brand, a link to `/spaces`: the `BrandMark` (28 px) with the product name beside it on one line, the name shown from the `sm` breakpoint up. Then, from the `xl` breakpoint (1280 px) up, the tenant as "/ <name>": for a user with more than one tenant that is the tenant switcher in its bar look (`<TenantSwitcher look="bar" />`, the name with a small arrow); otherwise the active tenant's name as text, once it has loaded. The console's own top bar draws the switcher with no props, the chip look. Below `xl` a user switches tenant in the profile menu, which lists the tenants at every width. Off the launcher a Spaces button (grid icon) follows. The centre slot comes next, and at the right end are Help, the notification bell and the profile pill (`ProfileButton`: avatar with initials, then the user's name and an arrow from `xl` up), last. `ShellChrome` publishes the height of the bar and the tenant banner as the CSS variable `--shell-top` on the document, and `SlidePanel` and `LeftSidebar` start 2rem below it (48px where nothing publishes it).

Spaces import only from `frontend/src/spaces-sdk/`, which has five entry points, `@medialake/spaces-sdk/ui`, `/media`, `/data`, `/shell` and `/agents`, set as aliases in `vite.config.ts` and `tsconfig.json`. The ESLint rule `spaces/sdk-only` (`eslint.config.js`) holds a customer Space to them. The `TabStrip` primitive (`shared/components/ui/primitives/TabStrip.tsx`) is exported from the `ui` entry point.

The Agents Space (`extensions/spaces/agents/`) rebuilds a chat's results tabs from its history (`useSessionTabs`) and stores the layout as one preference item per chat, `tabs:<sessionId>`. While it is open it registers a handler for the `results_refine` page tool in the frontend tool registry (`useFrontendToolRegistry`). `/chat/<id>` sends a user who can open Agents to `/s/agents/<id>` (`ChatSessionPage`); other users keep the full-page chat. A pending tab write is registered as in-flight work (`registerInFlightWork`), and `useTenantSwitch` waits for in-flight work (`drainInFlightWork`, at most 30 seconds) before it changes the active tenant; after the token refresh it clears the query cache and the active chat session. `useTenantSwitch` marks a tenant change from `onMutate` to `onSettled`, one mark per call (`beginTenantChange` in `shared/utils/inFlightWork.ts`); the change counts in the session store update that first carries the new tenant (`noteSessionTenant`), so a view mounted for that tenant still saves, and a tab write not yet sent while a switch runs, or after it changed the tenant, is dropped (`useSessionTabs.ts`). With no conversation chosen, Agents shows a start box; the first message starts a conversation through `startConversation` (`extensions/spaces/agents/1.0.0/src/index.tsx`), and the rail has a "New conversation" control. A first message that was not sent comes back in its own start box, marked as not sent; it is kept in page memory per user and tenant (`unsentByTenant`, `unsentKey`), and both that map and `startedIn` are emptied when the signed-in user changes or signs out (`subscribeToAuthSession` in `extensions/spaces/agents/1.0.0/src/index.tsx`). While a first message waits for its thread to send it, a tenant switch's drain, "New conversation", opening another conversation, or leaving Agents takes it back as not sent (`reclaim`).

Help and the profile live in the shell bar, so the Space area keeps no strip at its foot for floating buttons. `/spaces` shows the "no Spaces assigned" screen for a user who can open no Space (`Launcher.tsx`, `NoSpacesAssigned`). A preference that is not set answers 404 and reads as absent without an error log: `readItem` and the two deletes in `preferences.ts` pass `expectedStatuses: [404]`, an option of the API client (`shared/api/apiClient.ts`) that keeps a listed status away from the global error handler. `useWidgetDefinitions` sends its request only when the user can `read` `Dashboard` (`features/dashboard/api/hooks.ts`).

The Library Space (`extensions/spaces/library/1.0.0/`) is built from the same page components Console uses. Those pages create their links through `shared/components/navigation/spaceLinks.tsx` (`Link`, `useNavigate`, `useMappedNavigate`): with no `PathMapProvider` a link passes through unchanged, and Library wraps its pages in one map (`library/1.0.0/src/paths.ts`) that moves each address under `/s/library/`. A root link to an asset, a collection or an entity goes through the resource resolver (`features/spaces/resource.ts`, `resolveResource`), which picks the last-used Space that handles the kind, then Library, then Console (`LIBRARY_SPACE_ID`, `ResourceKind`). `openIn(spaceId, resource)` (`features/spaces/openIn.ts`) opens a resource in a named Space through the same resolver and resolves to `false` when nothing handles it. A Space's entry module may export `perPageNotice`; the shell then shows no Space-wide missing-scope notice and the Space's pages use `PageScopeNotice` (`SpaceRoute.tsx`).

Console's Assign screen at `/settings/spaces` (`routes/_layout/settings/spaces.tsx`, `features/settings/permissions/spaces/`) shows only to a user who holds the five raw permissions in `ASSIGN_SCREEN_PERMISSIONS` (`hooks.ts`), checked with `scopeGranted` because the CASL mapping has no subject for `permissions.assignments`. For each Space it finds or creates one permission set named `Space access: <id>` (`spaceSetName` in `spaceSet.ts`) that grants only `spaces.<id>:open`; the set is made when the first Team or user is added (`prepareAssign` in `api.ts`), not when the screen opens. It warns when a member's token is near the size limit: it measures the member's role set (`GET /tenants/<id>/members`, `fetchMemberRoles`), their sets and their Teams' sets with a browser port of `normalize_scopes` (`tokenSize.ts`), and "near" means `NEAR_LIMIT_MARGIN_BYTES` (100) bytes or fewer left (`tokenSize.ts`). When roles cannot be read it measures everyone as an Editor (`ASSUMED_ROLE_SET_ID` in `memberSize.ts`) and says so.

For a customer Space the sync step scans every script file it copies (`scriptProblems` and `customerFileProblems` in `frontend/scripts/sync-spaces.mjs`) and refuses an import, `require(` or `import()` outside the SDK entry points, `react` and the Space's own folder, and a direct network call (`fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource`, `navigator.sendBeacon`), naming the file and line. It is a guard against mistakes, not against a hostile author; `extensions/spaces/AUTHORING.md` lists what it misses. `pnpm build` runs `tsc --noEmit -p tsconfig.build.json` before `vite build` (`frontend/package.json`), so a type error in a Space fails the deploy build. `frontend/tsconfig.build.json` leaves out test files, because the UI build gets the `frontend/` folder alone and some tests import from `extensions/` (the guard `deployBuildBoundary.test.ts` fails for any other file that reaches outside `frontend/`); `pnpm typecheck` still reads the test files with `tsconfig.json`. The UI stack runs `pnpm run build` (`infra/constructs/edge/automated_ui_deployment.py`).

The setting `deployment.spaces_exclude_examples` (default `true` in `infra/config/defaults.py`) leaves example Spaces, those whose manifest says `"example": true` such as `feed-triage` and `starter`, out of the UI build. `infra/config/environments/dev/config.json` sets it `false`; `prod` and `euw` set `true`. The CDK context key of the same name wins when given (`spaces_exclude_examples` in `infra/space_sync.py`, called from `infra/app.py`).

## Related

* relates to [WebSocket Transport Service](../domains/websocket_transport/overview.md)

## Examples

The dominant data-layer pattern (verified adoption: 33 feature files), and the
envelope it consumes is the backend `{data, meta}` shape shown in
[API Runtime](api-runtime.md):

```tsx
const assetHooks = createResourceHooks<Asset>({
  name: 'Asset',
  basePath: 'assets',            // no leading slash — Ky client rule
  keys: createQueryKeys('assets'),
})

const { data, isLoading } = assetHooks.useList({ pageSize: 20 })
const update = assetHooks.useUpdate()  // invalidates the resource query keys
```

A normalized API error as surfaced to features (codes generated from the
backend exception hierarchy by `scripts/generate-error-codes.py`):

```ts
try { await update.mutateAsync({ id, displayName }) }
catch (e) {
  if (ApiError.isApiError(e) && e.code === 'VALIDATION_ERROR') {
    // e.details?: Record<string, unknown> — carries the backend error details
  }
}
```

## How to apply — UI + state recipes (verified shapes)

Surface/glass (signature verified in `config/surface.ts`):

```tsx
import { surfaceClasses } from '@/config/design-system'
<div className={surfaceClasses('card', { hover: true, rounded: 'xl' })}>...</div>
```

Zustand store convention (verified in `stores/selectionStore.ts` — internal store is not
exported; selector hooks + one actions hook are):

```ts
const useSelectionStoreInternal = create<SelectionState & { actions: SelectionActions }>()(...)
export const useIsSelected = (id: string) => useSelectionStoreInternal(s => s.selected.has(id))
export const useSelectionActions = () => useSelectionStoreInternal(s => s.actions)
```

Realtime subscription (signature verified in `shared/realtime/useRealtimeChannel.ts`):

```ts
const { status, degraded } = useRealtimeChannel(`dashboard:user:${userId}`, {
  onFrame: (frame) => queryClient.invalidateQueries(...),  // invalidation-grade payloads only
})
```

i18n: every user-facing string via `t()` with EN and FR added together — key parity is
test-enforced per namespace.

## Entity browse: cards, grouping and selection

**Content-sized cards and entity grouping.** The entities page defaults to grouped-by-type sections
when no valid saved grouping choice exists; an explicit persisted choice remains authoritative.
Entity presentation cards do not reserve a worst-case metadata box or empty second title line,
and the optional flat entity grid uses measured rows instead of asserting one uniform height. The
shared card shell keeps fill-height behavior by default, while entity cards and full vertical asset
cards opt into intrinsic height; horizontal asset cards and compact related-asset cards retain their
fixed geometry. Loading skeletons use intrinsic metadata and relationship-card estimates rather than
reserving space the cards do not use.

Grouped browsing uses the tenant-qualified entity-type catalog and count facets rather than
discovering sections from one global row cursor. `ConsoleFrame` (Console's frame, which `ConsoleGate` renders inside `AppShell`) non-blockingly warms only those two
navigation resources after tenant and `entities:read` resolution; entering the page renders cached
values immediately and revalidates them in the background. Catalog order plus nonzero facet totals
defines the sections. The first two groups load 25 authoritative rows each, or the sole group loads
50. Later groups reserve a bounded approach lane and start their own tenant-and-type query only when
that lane nears the actual clipping viewport; an `overflow-y` ancestor is used as the observer root
only when its rendered height fits within the browser viewport, otherwise the viewport is authoritative.
That distinction prevents an unconstrained, document-height `<main>` from making every group
intersect at once. Each group then pages independently in 25-row increments at its tail. Collapsing
unmounts cards and suspends paging while preserving the tenant-qualified query cache for re-expansion.
Ordinary document-flow grids use browser content visibility rather than stacked virtualizers. A facet
failure with no cached value falls back to the established global browse instead of presenting an
invented empty tenant; cached facet refresh failures leave the sections visible with retry.

Free-text search remains one global relevance stream and ungrouped mode retains the global `VirtualCardGrid`. Group headers carry facet totals and the visible type label, so their cards omit the repeated type chip while retaining the type in each accessible name. The toolbar reports facet totals in grouped browse and loaded results for the global stream. Entity Appearance preferences schema v2 adds a persisted, default-off Hide Empty Fields option that filters unresolved selected summary rows at render time without changing the selection or asset-card behavior. Same-type rendered rows whose nonblank canonical names match after Unicode NFKC, trim and lowercase receive an informational same-name cue; merged records are excluded and no merge action is inferred. Browse entity cards use the full asset-card action grammar: Favorite/Unfavorite inline, a centered Details button, and permission-gated Delete in the danger overflow menu. Search entity cards retain Favorite and Details but never Delete. Whole-card activation remains surface-owned, while Details always navigates explicitly.

Browse cards opt into a non-persisted entity-only selection store and render the shared checkbox in
the top-left media slot, a selected ring, and modifier-aware additive ranges. The centered type chip
reserves both corner lanes, leaving top-right mute and bottom playback chrome to playable media.
Flat and grouped modes share the same controller; grouped ranges include only rendered cards in
expanded groups, and filtering reconciles selection to the visible loaded universe.

Which type groups are collapsed is held in the entities browse store, not in the grouping
components, as a set of group slugs that both grouping components read and toggle. The set is
kept in the store, so it outlives the browse route unmounting and opening an entity and coming back
shows the same groups collapsed. It is also remembered per browser: the store reads it from
`localStorage` when it is created and writes it back on every toggle, so a page reload keeps the
groups collapsed; a missing, corrupt or unavailable stored value reads as nothing collapsed, and no
other part of the store is persisted (`features/entities/store/entitiesStore.ts`,
`features/entities/store/collapsedGroupsStorage.ts`,
`features/entities/components/EntityTypeGroups.tsx`).

The selection bar reports the count, clears selection, and enforces the 100-item delete bound. It
locks entity selection before confirmation and keeps checkboxes and modifier selection locked until
cancel, failure, or completion. Bulk deletion resubmits only a shrinking `notAttempted` subset for at
most four rounds; `deleted` and `notFound` outcomes leave selection while `rejected` and still-untried
items remain selected for correction or retry. Single and bulk terminal outcomes are pruned
immediately from entity list, search and detail caches. Authoritative non-search entity browse
queries and tenant facet counts are invalidated, while projection-backed search rows are left
pruned so a lagging projection cannot restore a deleted result.

The entity page and list also carry the merge dialog, an Activity panel that loads
around a linked row, pending and syncing rows, diffs, advanced run and batch filters, an Origin
tab, and Trash search by name. A `503 SEARCH_UNAVAILABLE` from the browse stream shows an inline
error with Retry and leaves the toolbar usable. In the asset detail Entities panel, links to a
trashed entity show an "In trash" status. Pipeline step errors render the per-operation outcome
table from `error.json`.

Generic virtual card grids and lists are selection-neutral unless a surface supplies a controller.
Asset surfaces pass the asset controller explicitly, entity browse passes its separate entity
controller, and blended search excludes moment IDs from the asset range order. This prevents entity,
collection, or moment identifiers from entering the asset selection store
(`stores/cardPreferencesStore.ts`, `features/entities/pages/EntitiesPage.tsx`,
`features/entities/components/EntityToolbar.tsx`,
`features/entities/components/EntityTypeGroups.tsx`,
`features/entities/components/EntityListCard.tsx`,
`features/entities/components/PresentationCard.tsx`,
`features/entities/components/EntitiesGridSkeleton.tsx`,
`features/entities/model/entityGroups.ts`,
`features/entities/view-renderer/sectionSkeletons.ts`,
`features/entities/api/index.ts`, `features/entities/store/entitySelectionStore.ts`,
`features/search/components/ContentResultList.tsx`,
`shared/components/cards/AppearanceDropdown.tsx`,
`shared/components/cards/actions/useEntityCardActions.tsx`,
`shared/components/cards/grid/useRangeSelection.ts`,
`shared/components/cards/primitives/CardRoot.tsx`,
`shared/components/cards/families/AssetCard.tsx`).

**Pipeline-list legibility.** The pipelines grid keeps non-hideable Name first and built-in Actions
last across persisted or dragged column order. All columns scroll together over the card's single
common background; rows and cells add no resting paint of their own, preserving the original table
appearance and row-level hover/error treatments. Name remains listed in the Columns popover as a
checked, disabled static row whose empty handle track aligns it with reorderable rows; the built-in
Actions column is omitted. The Name track absorbs remaining width down to a 10-rem floor. Enabled keeps
three-digit buffered counts on one line, Template Version places an available-version qualifier on a
smaller secondary line inside a 184-pixel track, and long names, principal labels and source-template
identifiers wrap within their cells rather than overlap an adjacent track. Native horizontal scrolling
remains available. Created By and Owner compose the permission-safe users-directory resolver with the shared actor
policy: known people render by name, the current person renders as You, platform actors render as
System, and an unresolved id remains the honest fallback. The shared Columns popover uses the project
React Aria Checkbox with fixed grip/checkbox tracks and one left-aligned label track, so all controls
remain aligned while columns are reordered (`features/pipelines/components/PipelineList.tsx`,
`features/pipelines/components/pipeline-columns.tsx`,
`shared/components/ui/data-grid/use-data-grid.ts`,
`shared/components/ui/data-grid/components/VirtualBody.tsx`,
`shared/components/ui/data-grid/components/RacTableBody.tsx`,
`shared/components/ui/data-grid/components/SortableColumnList.tsx`,
`shared/components/ui/data-grid/styles/data-grid.css`, `shared/components/ui/ActorLabel.tsx`).

Template update availability is fetched in backend-safe batches of at most 100 refs. Currency is
withheld while the answer for the current ref set is pending, fetching, paused, placeholder-backed or
in a refetch-error state; a changed list membership never borrows the previous ref set's map. This
prevents an old positive from appearing during filter, sort, pagination or route-remount transitions
and disappearing when the current server answer settles
(`features/templates/api/updateAvailability.ts`, `features/pipelines/components/PipelineList.tsx`,
`features/templates/components/TemplateUpdateAvailabilityChip.tsx`).

**Asset-detail completeness and inspection UX.** The asset-detail route mounts
`AssetDetailInitialLoad` independently of its active tabs and panel state. It reads every
marker-bar namespace/alias into the shared TanStack Query cache with 500-row segment pages and
follows cursors to exhaustion. A live source (an asset with a `mediaTimeline` or `sourceRef`)
preloads no lanes, because its lanes grow for as long as it is watched. While the source is still
`live` or `stalled`, each lane query waits for the asset read and asks only for the timeline's
tail range (`fromMs`/`toMs`), since the server refuses a whole-lane read of an open source. The
timeline withholds marker rows until the
corresponding cache entry is complete, so collapsing a group, hiding a lane or never opening the
Segment Metadata tab cannot produce a partial timeline
(`features/asset-detail/components/AssetDetailInitialLoad.tsx`, `api/segments.ts`,
`api/entities.ts`, `utils/liveSource.ts`, `components/players/video/MarkerTimeline.tsx`).

The same asset-detail pass draws each namespace card from its block's display settings: one
ordered list gives each field its place and one of three states, a row on the card, a row
behind the more-fields pill (where each row keeps its copy action), or not drawn at all; keys
the block does not name go behind the pill or are left out, as the block says; reads a segment
row's title and confidence from the fields its lane block names; groups repeated entity appearances by
entity while retaining every time anchor; and synchronizes active entity and segment rows with
player time. Provenance and lineage are recorded per version, so they live on the version history
rows rather than on the card or lane that shows one version. Each row of a namespace's or segment
lane's history has its own native "Provenance & lineage" disclosure built from that version's own
stamp: origin, schema (namespaces), confidence, writing step, write time, every model and the
`derivedFrom` artifact references, with a source-count badge on the collapsed summary; missing
facts are omitted rather than inferred. A segment lane's pending versions carry the same
disclosure in the panel's pending section, and a lane read through `candidate` is showing its
newest pending version. On the version a lane was showing, the row also lists the
lane rows' distinct sources (actor, run, model, time), deduplicated at lane level from the same
shared segment cache the lane reads. Namespace cards and segment lanes keep one attribution line
(writer, version, production or candidate) that opens the history on that version with its
disclosure expanded and scrolled into view; the versions pill and the lane chip open it on
production. Representation lineage remains on its separate representation-provenance surface
because namespace and segment reads do not establish a representation owner
(`components/metadata/VersionProvenanceDetails.tsx`,
`components/panels/asset-metadata/VersionHistoryPanel.tsx`,
`components/panels/segment-metadata/SegmentVersionPanel.tsx`,
`components/panels/asset-metadata/NamespaceCard.tsx`,
`components/panels/segment-metadata/SegmentMetadataTab.tsx`).

Dual side rails require a 1,536-pixel viewport; 1,024–1,535-pixel desktops keep one selected
inspector beside the media stage. The supported 800–1,023-pixel tablet layout keeps the switcher,
header, media stage and selected inspector in one stable order, bounds the inspector row, stretches
the existing panel mount to the full content width without overwriting its persisted desktop width,
and disables document-wide swipe switching so media gestures cannot change inspectors. Below that,
the selected inspector also fills the column under the stage, the stage row keeps at least 220 pixels
and the inspector row scrolls, so a phone shows the preview and no clipped panel. The global
shell exposes a first-focus skip link and asset detail is a labelled region rather than a second
nested main landmark (`shared/components/layout/AppShell.tsx`, `shared/components/layout/ConsoleFrame.tsx`,
`features/asset-detail/components/layout/AssetDetailLayout.tsx`,
`features/asset-detail/hooks/useResponsiveLayout.ts`, `shared/components/SidePanel/SidePanel.tsx`).

Asset-detail inspector selection is URL-addressable. `leftTab` accepts Files, Embedded, Pipelines
or Related and `rightTab` accepts Asset Metadata, Entities, Segment Metadata or Comments/Reviews;
changing a tab pushes history while a missing parameter is canonicalized once with replacement,
and the route's functional search update preserves navigation context, representation focus,
component/version and matched-time parameters. Zustand remains the rendered panel state. Route-backed
selections update the address first, then reconcile into the store; each history entry is marked
after its explicit tab intent is consumed, so a fresh shared link opens the named rail once while a
reload or return to the consumed entry preserves persisted collapsed rails. The route also knows when
it is being left: while a navigation to another page or asset is pending (the router has already moved
the location but still renders the asset matches), the consumed flag is held true and tab-search writes
are dropped, because a route-relative `replace` built in that window would be interpolated with the
destination's params and overwrite it as `/assets/undefined?<destination search>`. In-place Back/Forward
foregrounds only the side whose tab changed on single-panel desktop/tablet layouts, and an initial
link naming both sides foregrounds the right side. An explicit `leftTab` overrides the older `rep`
shortcut, while `rep` without a left tab still opens Files. Segment Metadata links on non-timed
assets canonicalize to Asset Metadata without erasing a merely persisted video preference. Confirmed browser navigation clears the segment
editor's dirty state before URL-to-store reconciliation, avoiding a second discard confirmation
(`routes/_layout/assets/$assetId.tsx`, `features/asset-detail/hooks/useAssetDetailTabSearchSync.ts`,
`features/asset-detail/context/SegmentEditorGuardContext.tsx`).

The inspection pass also makes collapsed file rows denser and omits a meaningless one-version
history; groups pinned embedded metadata by Container, Video and Audio behind one full-registry
action; distinguishes processing groups, running runs, past runs and produced catalog items; keeps
entity and mention counts aligned with the filtered rows; and removes filter controls from known
empty Related and Comments/Reviews states. When the Comments/Reviews toolbar is hidden, stale section
and query filters are ignored so both empty sections and the review action remain reachable. Values of a governed field are formatted from the field's catalog type and unit (a `kbps` unit
keeps its kilobits before display conversion), and a raw probe value with no field is shown by its
runtime type. The detail player uses the filmstrip frame then its playable
first frame instead of eagerly requesting an unreliable legacy `poster.jpg`
(`components/panels/files/VersionDeck.tsx`, `components/panels/embedded/EmbeddedTab.tsx`,
`features/pipelines/components/AssetPipelinesTab.tsx`,
`components/panels/entities/EntitiesTab.tsx`,
`components/panels/related/RelatedTab.tsx`,
`components/panels/comments/CommentsReviewsTab.tsx`, `shared/utils/fieldValue.ts`,
`components/players/video/OmakaseVideoPlayer.tsx`).

Speaker-turn rows keep identity and content separate: the speaker chip and seek range remain in the
header, while the complete spoken label wraps beneath them. Numeric unit confidence is finite-only
and rendered as a localized percentage labelled Transcription confidence; unmeasured rows omit the
field instead of showing `0.00` (`components/panels/segment-metadata/SegmentMetadataTab.tsx`,
`components/panels/segment-metadata/segment-model.ts`).

The transcript reader heads each change of speaker with a separator row (a colour dot, the display
name and, where it applies, a marker), outside the selectable row collection so row keyboard
navigation is unchanged. Where a cue's speaker comes from is decided by `transcriptSpeakerMode`:
when the asset has an `audio.speaker-turns` lane the reader loads it whole at `production` and gives
each cue the turn with the largest overlap (`turnForCue`); otherwise a transcript on an asset with no
`mediaTimeline` loads all its pages and shows its own `speaker` only when every row carries the same
non-empty `createdByRunId`, and shows nothing until the last page has loaded; any other transcript
(a live, many-run one) shows no speaker, so window-scoped `w{n}_spk_{m}` labels never appear.
`turnSpeakerLabel` names a turn row in this order: the row's voice cluster bound to a person
from `GET entities/voices/labels` (keyed `"{speakerAssignmentId}/{speaker}"`, only when the row has
no person of its own or got it by voice), then the row's person by its current name, then a
`speakerName` (marked Unverified with a tooltip when its `nameSource` is `transcript_inference`), then
the global speaker number, then a diarizer label the asset's interviews resolved to a person (the
asset's `has-participant` links keyed by the same `speakerId`, read once through `useAssetEntities`:
the participant whose range holds the turn's start, else, for a whole-run `SPEAKER_NN` label, the one
person every such link names; a whole-asset VoD run writes its turns before its interviews are
extracted, so those rows carry only the label), then the hour speaker `H{k}` or a single-run `spk_N`
through `speakerDisplayName`. A voice-derived person is dropped once voice matching is off or the hour
speaker's voice data is deleted, and a deleted or erased person is dropped. While the labels read
is loading or has failed the row's own fields decide. The colour hashes `personId`, else
`globalSpeakerId`, else `speaker` against the turns lane's colour spec, so a person or voice keeps
one colour across hours; speaker-turn lane rows use the same name, colour and marker
(`components/panels/segment-metadata/SegmentMetadataTab.tsx`,
`components/panels/segment-metadata/segment-model.ts`, `features/entities/api/index.ts`
`useVoiceLabels`).

Face recognition adds face name sources and the on-screen lane. A turn row whose
`nameSource` is `face_match` shows "Recognised by face" and one whose `nameSource` is
`voice_face_match` "Recognised by voice and face", each with an icon and text, never colour alone
(`SpeakerMarker`). When any turn row carries one of them the tab also reads `GET
entities/faces/labels` once (`useFaceLabels`, keyed `"{faceAssignmentId}/{hourFaceId}"`, at most 50
persons); a `face_match` person is dropped once `faceMatching` is false, and a `voice_face_match` one
when either voice or face matching is off. The `appearances.people` lane (who is on screen) uses the
same chip and marker through `appearanceLabel`: the face's cluster bound to a person now (when the
row's person came from the face), then the row's person, then the unnamed global face's current
number, then the hour face, each unnamed one rendered as `DETAIL.SHELL.SEGMENTS.FACE_UNNAMED`
("Face {n}") rather than the row's stored English `label`, which is not shown. A face-derived
person (`collection_match`, `voice_face_match`, `face_match`) is dropped once face matching is off or
the face's registry data is deleted; a card or reviewer name stays.

Live interview rows carry three extra cues, each read from a field job of the lane block, never
from a payload name. The field that holds the `progress` job shows a pulsing In progress chip when
it reads `live`; the field that holds `row_kind` shows a translated Ad break label in place of the
writer's English title when it reads `ad_break`; and the fields that hold `part_number` and
`part_ranges` show a "Part n of m" chip when the number is numeric and the ranges list at least
two. A field that holds any job is drawn by that job and is left out of the detail fields, and a
lane that holds no `progress` job never shows the chip. The `prose` field is the full-width
paragraph under the title, and a field's label is its catalog display name in the user's language
(`components/panels/segment-metadata/segment-model.ts`,
`components/panels/segment-metadata/SegmentMetadataTab.tsx`,
`components/panels/segment-metadata/identity-lanes.ts`).

Dense Entity and Segment inspector rows share `PanelCollectionRow` for inset selection/active
styling, background activation, nested-control isolation and text-selection protection. Panel row
activation sets marker selection without toggling it away and preserves the row's viewport
position when the editor mounts; timeline/player activation retains toggle semantics and may
reveal an offscreen row. Playback-active generic and entity rows do not scroll the outer right
rail, while transcript playback follows only within its nested reader
(`shared/components/panel/PanelCollectionRow.tsx`,
`features/asset-detail/store/assetDetailStore.ts`,
`features/asset-detail/components/panels/entities/EntitiesTab.tsx`,
`features/asset-detail/components/panels/segment-metadata/SegmentMetadataTab.tsx`).

**Schema-authoritative segment editing.** Selecting a segment seeks and inserts a compact
inspection block beneath that row without entering edit mode. A reasoned marker descriptor either
offers explicit Edit for supported schema fields or explains the permission, schema or control
reason the lane is read-only. The editor maps active-schema descriptors to project text,
multiline, numeric, select and switch controls; it sends only changed fields to the dedicated
segment-edit command, identifying the row by its id and start and basing the edit on the row's
`digest` as read (the bar it was opened from is not sent), and derives `Publish update`, `Submit for review`, `Save as draft` or
`Update draft` from the projection's authoritative write mode. Missing or malformed write mode
fails closed to review intent (`components/panels/segment-metadata/MarkerEditor.tsx`,
`api/segment-write.ts`, `api/segments.ts`).

The edit session lives above its presentation host, so draft values, inline errors, candidate
confirmation and stale-version state survive a responsive switch between the row-relative desktop
form and the focused right-side drawer. Selection changes, lane or panel collapse, candidate
switches, relevant filters, tabs, layout navigation and route departure pass through the shared
dirty guard; harmless search filtering may temporarily hide the selected row without discarding
its session. Confirmed close restores the selected row's scroll position and returns focus to Edit
(`components/panels/segment-metadata/SegmentMetadataTab.tsx`,
`components/panels/segment-metadata/useMarkerEditorSession.ts`,
`context/SegmentEditorGuardContext.tsx`, `components/panels/RightMetadataPanel.tsx`,
`components/AssetDetailPage.tsx`).

**In-player controls and Omakase shortcuts (Omakase 1.3.1).** The asset-detail video player
uses the DEFAULT theme's own in-player control bar, adjusted through the library's documented
surface. `buildDefaultThemeConfig` names `DefaultThemeControl.FULLSCREEN_TOGGLE` (the library has
no `FULLSCREEN` control) and, when the theme config sets
`skipSeconds`, adds the theme's transport row (`FRAME_BACKWARD`, `FRAME_FORWARD`,
`TEN_FRAMES_BACKWARD`, `TEN_FRAMES_FORWARD`); `OmakaseVideoPlayer` sets `skipSeconds: 10`, and
`retargetSkipButtons` turns the ten-frame buttons into 10-second skips by setting their public
`unit`/`amount` attributes through `chroming.getPlayerChromingElement`. The row is mute, captions and
speed on the left; back 10 s, back a frame, play, forward a frame, forward 10 s in the middle; the
timecode toggle and fullscreen on the right. The in-player chroming renders its `media-controller`
with `nohotkeys` and has no shortcut option, so with `keyboardShortcuts` set the hook builds a
standalone `ControlBar` in a hidden container purely for its `keyboardShortcutsEnabled` shortcuts
(`installOmakaseShortcuts`): a shortcut binds only when its component is in the bar's template, so
the template lists exactly those components, and the bar is destroyed before the player. With
`'focus'` the install is wrapped in `createFocusScopedShortcuts`, so the bar exists only while that
player is in use. For a
video the page's `useAssetDetailKeyboard` gets `playerOwnsKeys` and binds no player key, nor ←/→
asset navigation (Omakase steps frames there), and the `?` overlay lists
`OMAKASE_PLAYER_SHORTCUTS`. The search-match marker bar draws on the chroming's
`<omakase-marker-bars>` above the scrubber, in and out of fullscreen. The local Omakase patch
applies to 1.3.1 (`shared/player/inPlayerControls.ts`,
`shared/player/useOmakasePlayer.ts`, `components/players/video/OmakaseVideoPlayer.tsx`,
`hooks/useAssetDetailKeyboard.ts`, `frontend/patches/@byomakase__omakase-player@1.3.1.patch`).

**Registered caption playback.** Video asset detail discovers a current managed `text/caption`
WebVTT representation from the asset tree, signs its location and loads it as an Omakase text
sidecar after the main media is ready. The wrapper selects and shows that track, enables
Omakase's native `TEXT_TOGGLE` control in the themed control bar, retries a refreshed signed URL
after a failed load, keeps a successful track across signature-only refreshes, and removes all
sidecars before source replacement or player teardown. Explicitly selecting the VTT in Files still opens the standalone timed-text
viewer (`components/players/video/captionTrack.ts`,
`components/players/video/OmakaseVideoPlayer.tsx`, `shared/player/useOmakasePlayer.ts`).

## TAMS playback start-up

**Session restore judges the restored tokens.** `CognitoAuthProvider.restoreSession` decides
whether to force a refresh from the expiry of the tokens Amplify returned (`expiresIn`, the
access token's `exp` minus now), not from the `TokenManager`. A new tab starts with an empty
`TokenManager`, which always reads as expired, so every new tab used to pay a forced Cognito
refresh before the first API call (`features/auth/providers/CognitoAuthProvider.ts`).

**One TAMS resolve, started by the route loader.** After the asset read, the
`/assets/$assetId` loader recognises a live-source asset (`isLiveSourceAsset`) and, without
awaiting, prefetches the player's TAMS resolve under the same query key and fetcher
`useSourcePlayback` reads (`sourcePlaybackQuery`, `source-tams:{phase}` with the phase from
`sourcePlaybackPhase`), dynamically imports the `LiveSourcePlayer` chunk and warms the Omakase
bundle (`preloadOmakasePlayer`); for any other video asset it only warms the Omakase bundle, and
for an image, audio, document or other asset it warms nothing, since that page never loads
Omakase (`features/asset-detail/utils/warmAssetPlayback.ts`). The player then finds the descriptor in the cache instead of
starting the resolve after its chunk loads. `useInPlayerDownload` reads the cached asset without
fetching it and skips its proxy-only resolve for a live-source asset, which has no
representation to pin; an asset not yet cached still resolves. A second `marker-bars` read on
an in-app revisit is the head-moved invalidation in `LiveSourcePlayer` (the cached asset's head
is older than the refetched one), which is new media and stays
(`routes/_layout/assets/$assetId.tsx`, `features/asset-detail/api/playback.ts`,
`features/asset-detail/hooks/useInPlayerDownload.ts`).

**A live TAMS load starts at the live edge.** The local Omakase patch
(`frontend/patches/@byomakase__omakase-player@1.3.1.patch`, wired in `frontend/pnpm-workspace.yaml`)
removes the forced hls.js `startPosition = 0` from Omakase's `anchorTimelineAtFirstFragment`, so a
sliding-window load starts at hls.js's live sync point instead of fetching the window's first
segment and then seeking to the live edge (one segment before the first frame instead of two).
The method's one-shot `FRAG_BUFFERED` seek to `liveSyncPosition` is kept; media time 0 is still
the window start. `shared/player/__tests__/omakasePatch.guard.test.ts` fails when the installed
dist loses the change; the upstream note is
the Omakase live start-position report.

**Preconnect to the segment host.** A TAMS player reads segments from the store's presigned
URLs on a host the page has not contacted. `LiveSourcePlayer` watches its own resource timings
(`watchSegmentOrigin`, a `PerformanceObserver` that ignores entries from before the player
mounted) and stores the origin of the first cross-origin XHR that is not an API URL, without
path or query, in `localStorage` under `ml.tams.segmentOrigin.{connectorId}`. On later visits
the asset route loader and the player add one `<link rel="preconnect" crossorigin>` for that
origin (`preconnectSegmentOrigin`), accepting only an exact `https` origin read back. The first
visit in a browser profile gets no benefit (`shared/player/segmentPreconnect.ts`,
`features/asset-detail/components/players/video/LiveSourcePlayer.tsx`).

**Panel preload waits for the player.** `AssetDetailInitialLoad` (the entity-relation walk, the
marker-bar projection and, for a file asset, every lane's pages) renders its readers only once
the asset-detail store's `playerSettledAssetId` names the asset. `PlayerContainer` sets it when
the player reports ready (`onControlsReady`; only the Omakase video and audio players and the
live-source player report), after `PLAYER_SETTLE_FALLBACK_MS` (3 s) when it has not, and at once
for a viewer that never reports ready (image, document and the rest); an `embedded` player
(cards, the entity hero) never marks it. So those reads no longer
start alongside the player's resolve, flow and segment requests. Queries a visible tab or the
player's own timeline issues are not gated, and the app-shell reads the measurement listed with
them (the downloads activity, notifications, the chat runtime's agents list, the entity type and
facet warm-up in `ConsoleFrame`) are not asset-page queries and are left alone
(`features/asset-detail/components/AssetDetailInitialLoad.tsx`,
`features/asset-detail/components/players/PlayerContainer.tsx`,
`features/asset-detail/store/assetDetailStore.ts`, `features/asset-detail/constants.ts`).

**Runtime config and the asset route start earlier.** The build-only Vite plugin
`awsExportsPreload` (`apply: 'build'`) prepends `<link rel="preload" href="/aws-exports.json"
as="fetch" crossorigin="anonymous">` to `index.html`, so the config read starts with the HTML
rather than after the entry chunk runs; local dev, which serves no such file, gets no preload,
and neither does a Storybook static build, whose Vite config hook drops the plugin
(`withoutAwsExportsPreload` in `.storybook/main.ts`). `pnpm typecheck` checks `vite.config.ts`
and the plugin it imports as a second program (`tsc --noEmit -p tsconfig.node.json`, which is no
longer a composite project referenced by `tsconfig.json`, so the plugin may belong to both
programs without TS6307 or TS6305).
`loadAwsConfig` makes its first read with the default cache mode so the preload can answer it,
and re-reads only a non-2xx answer with `cache: 'no-cache'`, which keeps the guard against a
stale 403 from a CDN race at deploy. CloudFront may answer both `index.html` and
`aws-exports.json` from the edge for up to 60 s: the UI build uploads `index.html` and the
aws-exports generator writes the config with `public, max-age=0, s-maxage=60, must-revalidate`,
so browsers revalidate both on every use while the edge skips the origin round trip on a cache
hit (the static cache policy has MinTTL 0, so the former `no-store` made every boot a Miss). Each
deploy drops them: the build invalidates `/`, `/index.html` and `/aws-exports.json` (`/` is its
own cache key; the SPA router passes it through to the default root object), and the generator,
which writes after that invalidation, invalidates `/aws-exports.json` itself with
`cloudfront:CreateInvalidation` on its own distribution only. The file holds only public
identifiers (pool and client ids, endpoints; the app client has no secret)
(`infra/constructs/edge/automated_ui_deployment.py`). On a direct load of an `/assets/…` path, `main.tsx` asks the
router to load the matched routes' lazy chunks (`router.getMatchedRoutes` and
`router.loadRouteChunk`, which run no loader and need no session), in parallel with the config
and session bootstrap; it does not warm Omakase, because which asset it is is not known until the
route loader has read it
(`config/awsExportsPreload.ts`, `config/awsConfig.ts`, `main.tsx`, `frontend/vite.config.ts`).

## The live-source player scrubs with the hour's filmstrip

`LiveSourcePlayer` resolves the asset's `still/filmstrip` with `useScrubThumbnailUrl`, as
`OmakaseVideoPlayer` does, and passes it to `useOmakasePlayer` as `thumbnailVttUrl`, which Omakase
applies live. A live hour has one when `live-source-filmstrip-pipeline` is installed: its frames
and VTT index are in Media Lake's managed S3 and load through `/media/thumb` under the tenant's
media session (see the assets domain); most assets have
none, and absence passes no track.

The filmstrip's cues are seconds from the hour's timeline `start`, while player time 0 is wherever
the TAMS load began (`tamsMediaStartTime`). `thumbnailOffsetSeconds` computes the difference
(`features/asset-detail/utils/liveSource.ts:170-177`). Below 0.05 s the stored VTT URL is passed
as is. Otherwise the player reads the VTT after `whenMediaSessionReady`, and `shiftThumbnailVtt`
moves every cue by the offset, drops cues that end at or before 0, starts a straddling cue at 0
and makes each relative target absolute against the VTT's URL (`cueImageUrl`), because the
rewritten track is served from a `blob:` URL, which the effect that creates it revokes when the
text changes (`liveSource.ts:199-211`; `useLiveScrubTrack` in
`features/asset-detail/components/players/video/LiveSourcePlayer.tsx:128-166`). No track is
passed until the load has started. The head-moved invalidation that re-reads the segment plane
also invalidates the filmstrip resolve and its shifted copy, so each new window's cues appear.

Omakase draws the thumbnail track on a TAMS load (verified on a test deployment) only because of
two further settings. `useOmakasePlayer` passes `{trackType: 'THUMBNAIL_TRACK', fileFormatType:
'VTT'}` to `chroming.setThumbnailTrack`: without a format Omakase probes the URL's extension and
then sends a `HEAD`, which a `blob:` URL refuses, and options replace Omakase's default
`{trackType}` instead of merging with it, so both keys are needed
(`shared/player/useOmakasePlayer.ts`, the thumbnail effect). Omakase then reads the `blob:` track
with `fetch()`, so the CloudFront CSP's `connect-src` allows `blob:`
(`infra/constructs/edge/frontend_site.py`, `_create_security_headers_policy`).

## Interviews open at their start, with their range in the scrubber

**Linked range in Omakase's scrubber.** `useOmakasePlayer` builds a second marker-bar port,
`progressBarHost`, with `ChromingTrackDestination.PROGRESS_BAR`; Omakase draws that one bar inside
the theme's own `<omakase-time-range>`, not over the picture. `useMarkerBars` drives it from its
own `MarkerBarRegistry`: the linked range (`client:linked-range`, formerly
`client:search-match`) is a search match, or an interview's span when the link carries `?parts=`.
`linkedRangeMarkers` draws one `TEMPORAL_SPAN` per part, so a joined interview's ad breaks are the
gaps, and the bar is labelled `PLAYER.INTERVIEW_RANGE`. The overlay (`MARKER_BARS`) host carries
nothing while `overlayLanes` is off (`shared/player/searchMatchBar.ts`,
`features/asset-detail/hooks/useMarkerBars.ts`, `shared/player/useOmakasePlayer.ts`).

**`?parts=` on `/assets/$assetId`.** `start-end` pairs in seconds, comma separated, at most 16,
validated by `parseRangeParts` (`routes/_layout/assets/$assetId.tsx`). Entity surfaces write it with
`serializeRangeParts`: the gallery tile, its timestamp chip (now a link), the table row, the legacy
related-assets card, the interview header and the interview rows on person, organization and topic
pages (`InterviewRangeLink`).

**Hour time on the live-source player.** A TAMS load's time 0 is its first segment, which can start
before the hour's `start`. `LiveSourcePlayer` computes `offset = timeline.start − tamsMediaStartTime`
and hands `onControlsReady` controls whose `seek` takes hour seconds and adds the offset, as
`SegmentPreview` does. Its own time store stays in player time for the clamp and is mirrored into
`detailPlayerTimeStore` as hour time, so the lanes, the transcript and the Segments tab follow the
picture; it now binds Omakase's keyboard shortcuts and draws the linked range shifted by the
offset. The "Available from" footer shows only when `isMediaMissingBeforeStart`: `availableFrom`
later than `timeline.start` by more than `AVAILABLE_FROM_TOLERANCE_MS` (1 s)
(`components/players/video/LiveSourcePlayer.tsx`, `utils/liveSource.ts`).

**Wall-clock time on a live-source asset.** When the timeline's `clock` is `epoch_utc` or
`epoch_tai`, `wallOriginMs` gives the UTC instant of hour time 0: a TAI start is read as 37 s ahead
of UTC, and a declared `offsetSeconds` is added. An `unknown` clock, or none, has no wall time.
`AssetDetailPage` provides the origin once (`AssetWallClockProvider`), and `useAssetTimeFormat`
gives the marker timeline (ruler, playhead readout, marker names), the Segments tab rows and
transcript, the marker editor and the version panel's ranges a formatter that shows `HH:MM:SS` in
the user's chosen zone (`preferredTimeZone()`, else the device's). Outside the provider, or for
another asset, each surface keeps its own `mm:ss`. `LiveSourcePlayer`'s footer row reads
"Recorded" and the instant under the playhead in ISO 8601 with the zone's offset
(`2026-12-14T17:09:07-05:00`). Omakase's control bar keeps asset time, as its time formats are
media time and timecode only. Display only: seeks, `?t=` and stored times stay in hour time
(`shared/utils/wallClock.ts`, `hooks/useAssetTimeFormat.tsx`). While paused, `useOmakasePlayer`
keeps its time store on the `<video>` element's own position (`seeked`, `timeupdate`), since
Omakase reports time only while playing and on its own seeks: a live load starts paused at its
live edge, about an hour in, and the store otherwise read 0 until play.

**One embedded player.** `EmbeddedAssetPlayer` renders the asset page's `PlayerContainer` with
`embedded`: its own time store, no stored-position resume, no lane reads, no page "settled" signal,
and keyboard shortcuts bound only while it is in use (`keyboardShortcuts: 'focus'`,
`createFocusScopedShortcuts`: armed by a press or focus inside the player, released by one outside,
and arming one player releases the previous one). The deep-link seek is `useDeepLinkSeek`, shared
with the asset page; embedded, it verifies the seek against the media element and retries. Only the
feature-size entity hero uses it (`player="full"` on `MediaRenderer`, lazy-loaded through
`EmbeddedCardPlayer` at `cueSeconds`, marking `cueSeconds`–`cueEndSeconds` and `cueParts`). The
hero's box is 16:10 by default and 4:5 or 2:3 when configured, not 16:9, so the player's root
carries `data-player-fit="box"` and `omakase-player.css` stretches the default theme to the whole
box and letterboxes only the `<video>`: the bar runs along the box bottom, not the picture's
(`components/players/EmbeddedAssetPlayer.tsx`, `components/players/video/omakase-player.css`,
`hooks/useDeepLinkSeek.ts`, `view-renderer/KeyArt.tsx`).

**One card video player.** Every card that plays video (asset search results, the `/assets` and
collection grids, search moments, entity cards, the entity gallery tiles, the related-assets cards
and a compact entity hero) renders `CardVideoPlayer`. It uses Omakase's `stamp` theme, whose video
fills the card's media area and whose control bar (`<omakase-time-range>`) runs along that area's
bottom edge at full card width; the theme is exempt from Omakase's rule that hides the bar under
200 px. The card's range (an interview's parts, else `cueSeconds`–`cueEndSeconds`, or a moment's
span labelled as a search match) is drawn inside that bar by `useLinkedRangeBar`, the same hook
`useMarkerBars` uses for the asset page, so nothing is laid over the player. Shortcuts are
focus-scoped as on the embedded player. For a TAMS load the cue and the range are shifted by
`originSeconds − tamsMediaStartTime` and wait for the load to report it. The range registry is
rebuilt per `mediaLoadId` (from `useOmakasePlayer`), because Omakase clears the chroming's markers
on every load, an in-place reload (a live hour closing, a presigned URL refresh) included
(`shared/components/cards/media/renderers/CardVideoPlayer.tsx`,
`shared/components/cards/media/renderers/VideoRenderer.tsx`,
`shared/components/cards/families/SegmentPreview.tsx`, `shared/player/useLinkedRangeBar.ts`).

**Interview timing on the entity page.** `interviewSpanOf` reads an interview's hour
(`metadata.hourAssetId`, else `primaryAssetId`), its start and end (`primaryAssetEdge`, else
`metadata`) and its parts and breaks (`readInterviewParts`). `InterviewTiming` renders start, end
and duration, the part chips and the breaks under the header badges, each time a link to the hour;
the title links to the interview's start (`features/entities/model/interviewSpan.ts`,
`features/entities/view-renderer/InterviewTiming.tsx`).

## Guest joins, story bands and the story page

**Guest joins.** `/assets/$assetId` takes two more search params: `ts`, the range's
own start when the player opens later (`t`), and `gj`, the guest's first turn. The route passes
`ts` only when `ts <= t`, and `searchMatchSpan(start, end, parts, {rangeStartSeconds,
guestJoinsSeconds, kind})` keeps a range start only below the open point and a guest only inside
`[rangeStart, end)`; parts are validated against `[rangeStart, end]`, and `linkedRangeMarkers`
draws the range from the range start. `useLinkedRangeBar` (every player that draws a linked range:
the asset page, the live player, the card players, the embedded hero) appends
`guestJoinsMarker`, a `TEMPORAL_MOMENT` with `data.kind: 'guest-joins'`, its own `segmentId` and
the `people` token colour, after the range markers; a click seeks to it. `useMarkerBars` and
`CardVideoPlayer` label it `PLAYER.GUEST_JOINS`, and a `story` span `PLAYER.STORY_RANGE`
(`shared/player/searchMatchBar.ts`, `shared/player/useLinkedRangeBar.ts`,
`routes/_layout/assets/$assetId.tsx`).

`interviewSpanOf` now returns `kind` (`interview`, `monologue` behind `contains-monologue`, or
`story` behind `contains-story`, whose parts come from the edge's `parts`) and
`guestStartSeconds` (the edge's `guestStartTime`, else the metadata's, kept only strictly inside
the interview). `spanLinkSearch(span, 'guest' | 'start')` writes `t` (the guest start for
`'guest'`), `ts` when `t` is later than the start, `te`, `parts` and `gj`. `InterviewTiming`'s
title link and "Open in player" open at the guest; with a guest start the row shows "From the
guest" and "From the start", and a part chip carries `gj` only when the guest joins in that part.
`InterviewTiming` and `InterviewTitleLink` render for interviews and monologues only: for a
`story` span they render nothing (the plain title), because the story's header is its title,
status and start and its hero (`KeyArt`, cue kind `story`) already shows the range labelled
`PLAYER.STORY_RANGE`; the asset route carries no range kind, so a story link from the header
would have labelled the range "Interview".
The entity mapper keeps `primaryAssetEdge.guestStartTime` and `parts`, and the card chain carries
`cueRangeStartSeconds`, `cueGuestSeconds` and `cueRangeKind` (`cueFields(cue, end, parts, {guest,
kind})` cues the art at the guest) through `AssetCardData` to `VideoRenderer` (the card player's
span) and `EmbeddedCardPlayer` → `EmbeddedAssetPlayer` (the hero). The asset gallery, the related
assets cards, relationship cards and `InterviewRangeLink` read `guestStartTime` off their edge
with `edgeGuestSeconds` (`features/entities/model/interviewSpan.ts`, `model/entityCard.ts`,
`shared/utils/edgeTime.ts`).

**Story bands on the player.** On the `editorial.stories` lane a `kind: 'story'` row is a band:
`storyBandColor` paints it the story's `colorBy` colour at alpha 0.35 (`rgba()`, the lanes draw
on a canvas) and a `part` row the full colour, in both colour paths (`MarkerBarMarkerFeeds`'
`resolveColor` and `MarkerTimeline`). The feed's `resolveLink` stamps a band marker's
`data.linkEntityId` with its `storyEntityId`; `useMarkerBars`' click handler navigates to
`/metadata/entities/{storyEntityId}` for such a marker (through `useRouter({ warn: false })`, so the
hook still works without a router) and keeps seek-and-select for every other marker
(`features/asset-detail/hooks/storyBand.ts`, `shared/player/markerBarProjection.ts`).

**Story page renderers.** `relationship-list` gains `renderer: 'parts'` and `'proposals'`, listed
in `RelationshipRenderer`, `ViewRelationshipProfile.renderer`, `RELATIONSHIP_PREVIEW_DEFAULTS`
(8 each), `sectionSkeletonSpec` (`RELATIONSHIP_PARTS_SKELETON`, 72 px rows) and the view
builder (`STORY_RENDERER_RELATIONSHIP_TYPES` / `storyRendererMismatch` in
`componentCapabilities.ts`: the inspector offers each only on its own relationship type, the
client mirror of `ENTITYVIEW-046`). `StoryPartsList` sorts the incoming `part-of-story` rows by
the edge's `startAt`, then `hourAssetId`, then `startTime` (rows without `startAt` last) and draws
a kind badge, the time range, the part's name (its page), a two-line description and "Play"
(`spanLinkSearch(span, 'guest')` on the part's hour). When the section total is larger than its
first page (`pageSize` 50) it walks the section route's cursor with `useCursorPages` (100 per
page, at most two pages, the 200-part story cap), draws the whole set once the walk ends, and
shows "N of M" under the first page while it cannot; the generic "View all ›" footer is not
drawn for `parts`. `StoryProposalsSection` reads
`possibly-same-story` in both directions, dedupes by counterpart keeping the newest
(`proposedAt`, else `createdAt`), and shows the other story's name and status, the translated
reason, the score as a percentage, "Open" and "Dismiss" (the shared `confirm`, then
`useDeleteRelationship` on the edge's source; 403 shows `common:ERRORS.FORBIDDEN`). A
`relationship-list` section without a label reads `RELATIONSHIP_HEADINGS.*` from
`relationshipSectionHeading` (`part-of-story` → Parts or Story by counterpart, `has-key-entity`
by counterpart type, `possibly-same-story`, `contains-story`), else the untitled heading as before
(`view-renderer/relationships/storySectionModel.ts`, `StoryPartsList.tsx`,
`StoryProposalsSection.tsx`, `relationshipSectionModel.ts`).

## The identity review screen

Identity questions are reviewed on `/review/identity` (file route
`routes/_layout/review/identity.tsx`, gated on `Review:read` by the parent `/_layout/review`
route; search param `item` is the picked question's review id). The screen has no rail item of
its own: it lights `review`, and is reached from the Identity queue on the review home
(`ReviewPage`, a button shown when the queue `identity` is selected), from any row or link to
an `identity.proposal` review (`ReviewDetailRoute` redirects there with `item`), and from the
palette entry `nav-review-identity` (`navigation:NAV.REVIEW_IDENTITY`).

A review opens on one of four screens (`reviewScreenOf`, `utils/identity-screen.ts`): the three
`ReviewMode` values, and `identity` for a review with an `identity.proposal` payload. The screen
is derived on the client; `identity.naming` and `identity.merge` reviews keep the asset
workspace (`WorkspaceShell`), because they play an asset.

`IdentityReviewScreen` (`features/review/components/identity-screen/`) pages
`reviews?type=identity&status=…&assignee=…&proposalGroup=…&proposalKind=…&q=…` through
`useIdentityProposals` (`createResourceHooks` over `reviews`, `useInfiniteList`, 25 per page;
`api/identityProposalHooks.ts`) and reads a linked review that is not in the loaded list
through `useReviewDetail`. The queue's tab sets `status` and `assignee` (`tabScope`,
`utils/identity-screen.ts`): **Mine** is `assignee=me`, **Unassigned** `assignee=unassigned`
(both open statuses only, the saved filter's assignee rules), **All open**
`status=pending,in_progress` and **Done** the terminal statuses; `status` takes one status or a
comma-separated list. `proposalGroup` is a family of kinds (`voice`, `face`, `name`,
`evidence`: the part of a kind before its dot). The Reviews API compiles it to the family's
kinds. A `type=identity` listing asked with `include=proposalGroups` also returns
`meta.proposalGroups`: the count per family over the listing's own scope without its kind and
family filters (`search_gateway.proposal_group_counts`; advisory, absent on a search outage).
The paged list never asks for it; `useIdentityQueueCounts` asks once per tab, for one item, so
the tabs and the family filter keep their numbers while the reviewer moves between families.
The screen renders:

- `IdentityReviewQueue`: the tabs with their counts (none on **Done**), one filter holding
  every family with its count and each family's kinds, a search over the titles, and one row
  per review: kind, the sides ("A ↔ B" with any context person after them, or the candidates as
  a list), score, age, the assignee, **Retry** on an open review whose decision could not be
  applied, and the status on a closed one. Every filter applies on the server; the next page
  loads when the end of the list scrolls into view (an `IntersectionObserver`, with a button
  where there is none). **By person** (`groupByPerson`, kept in local storage) files the loaded
  reviews under each person they name, the busiest first and the unnamed ones last; a review
  about two people is filed under the one with more loaded reviews (the first named on a tie)
  and shown again, marked, under the other, and J / K walk `groupedOrder`, which visits each
  review once. Moving to a review opens its group. A person card counts each asset once,
  from its face rollups, voice appearances and asset links (`useSectionAssets`); the record's
  own `assetCount` counts links and is not shown. With link rows still unread the count is
  a floor ("3+ assets").
- `IdentitySideCard`, one per side. A person side is read only for a reviewer with
  `Entity:read`; anyone else gets the name the question carries and a line saying the records
  are not available to them, with no read and no link to the person. With access it reads the
  person (`useEntity`: name, aliases, photo, identity badges), its facts (`cardFacts`: the
  person type's card columns from `useEntityTypes` and `summaryColumns`, minus what the header
  shows, then short record values through `personFacts`), totals and assets
  (`useEntityRollups`, `usePersonVoices`), stored faces (`useEntityFaces`, crops signed with
  `useSignedMediaKey`), up to two voice clips (the first place each voice is heard, opened at
  that voice's first turn in the hour's `audio.speaker-turns` lane; `speakerTurns`,
  `features/entities/model/voiceTurns.ts`) and linked records grouped by entity type
  (`useEntityRelationships`, `groupRelated`). Each read fails on its own. A cluster side has no
  record: it shows its number and the evidence from the asset it was found in
  (`evidenceForSide`).
- `IdentityEvidenceStrip`: the evidence no cluster side claimed (`sharedEvidence`), each entry
  with its crop, the asset title (`useAssetTitles`), a link that opens the asset at the
  evidence time (`?t=` seconds) and a Play button (`PlayMomentButton`, the one button every
  playable moment on the screen uses).
- `IdentityMomentPlayer`: the moment picked with a Play button, played in place by the asset
  page's own player (`EmbeddedAssetPlayer`, loaded on demand, opened at the moment's time). Its
  region carries `data-own-keys`. The screen's single-letter keys stay quiet while focus is in
  that region, in a field, or in an open list, menu or dialog (`keyBelongsElsewhere`).
- `IdentityDecisionBar`: one horizontal bar offering exactly the item's `allowedDecisions`,
  each with a key (`DECISION_KEYS`). A key or a click picks a decision; submitting the form
  (Enter) sends it. It asks for the survivor of a `name.variant` merge and for one listed
  person for `choose` (buttons), and for the person of `bind_to` (a person search over
  `useEntities`); `proposalDecisionBlocker` gates the submit. It posts `reviews/{id}/decision`
  with the generic verb (`verbForProposalDecision`: effects approve, refusals and dismissals
  reject) and the pruned `identityDecision`. `J` and `K` move between questions.

The list renders from the search projection, which carries `purpose` and the stored-only
`identity_proposal` payload for this purpose. Strings are in `review.json` `IDENTITY_SCREEN.*`
and `IDENTITY_QUEUE.*`, and `navigation.json` (EN and FR).

## Rail items and section lanes

A rail item owns the URL prefix `sectionPath ?? path` (`LeftMenuSidebar.tsx`); Collections
enters at `/collections/all` and owns `/collections`. A section gets a secondary lane only when
the user can see at least two of its lane items (`laneSectionIdsFor`), so a user who may only
read collections gets a plain rail item. The Collections lane holds All (`Collection:read`),
and under Manage, Types (`CollectionType:list`) and Orphaned (`Collection:admin`); each keeps
the gate of its route. A lane item marked `sectionDefault` is lit on routes no item path
matches (All on a collection's own page, Fields on `/metadata/schema`; `activeLaneItemPath`).

Collections and Metadata have no permission of their own. Each is `laneGated`: it shows when
the user can see at least one of its lane items, and its rail link opens the first of them, so
it never points at a page the user may not open (a user with only `CollectionType:list` gets
a Collections item that opens Types; a user with only `Schema:read` gets a Metadata item that
opens Fields).

Entities and Schema are one rail item, `metadata`, which owns `/metadata`. Its lane holds
Entities (`Entity:read`), and under Schema, Fields, Blocks and Profiles (`Schema:read`). It is
also `soloTakesOver`: a user who can open exactly one of its pages gets that page on the rail
under its own label and icon (a user with only `Entity:read` sees Entities). `railItemsFor`
computes the rail for a user.

The review home lists duplicate assets with the queues (`QueueSidebar`, `duplicates`): an
entry with the pending count that opens `/assets/duplicate-review`, shown to users who may
`update` `Asset`, the gate of that page. Duplicates stay in the Asset Service; the entry is a
link, not a review queue.

**Feature-size entity header player.** A stacked entity view whose header sets `mediaSize:
"feature"` (the seeded Interview and Scene views, and any custom view) and whose primary asset
is video or audio renders `FeatureMediaPlayer` instead of the pooled card preview. It is built
from the shared player foundation, so player upgrades and settings reach it: `useOmakasePlayer`
with the DEFAULT theme (video, in-player bar fullscreen-only, no floating time) or the AUDIO
theme (waveform, its own bar off); the shared standalone `ControlBar`
(`shared/player/controlBar/PlayerControlBar`, keyboard shortcuts on, `media: 'audio'` drops
frame steps, captions, timecode toggle and fullscreen) below the frame; and `MarkerBarRegistry`
drawing the entity's span (`spanMarkerBar`, mirrored onto the chroming for fullscreen). The span
is the primary-asset edge's `startTime`/`endTime` (`EntityCardArt.cueSeconds`/`endSeconds`), and
`shared/player/playbackSpan` enforces it from the player's events: cued to the start once per
asset, playback begun inside the span pauses at its end, playback begun elsewhere runs on, and
play from the parked end replays the span. The player loads with the page, paused and unmuted,
and is never released on scroll. `KeyArt` frames it through its `media` slot, so the change
chip and the tint remain. `useOmakasePlayer` exposes `controlBarHost` for the default, omakase
and audio themes and destroys every standalone bar before the player
(`features/entities/view-renderer/FeatureMediaPlayer.tsx`, `StackedHeader.tsx`, `KeyArt.tsx`,
`shared/player/playbackSpan.ts`, `shared/player/spanMarkerBar.ts`,
`shared/player/controlBarHost.ts`, `shared/player/controlBar/controlBarTemplate.ts`,
`shared/player/useOmakasePlayer.ts`).

## Grounded claims

Material propositions below are Claims: each is anchored to the executing lines in
`openwiki/.claims/` and rechecked by OpenWiki on `--update`, so a change under a cited
range flags the bullet.

- `useRealtimeChannel` forwards an inbound frame only when its `type` is subscribed **and** its `channel` (when present) equals the hook's channel.
- `useCommentsLive.onMessage` also checks the comment's subject id before touching the list cache.
- The `realtime-ws-send` bridge only sends when `readyState === WebSocket.OPEN`; otherwise the frame is dropped (the hook resubscribes on `realtime-ws-open`).
- The socket URL embeds a freshly fetched access token on every connect.
