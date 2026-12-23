/**
 * Entity-view renderer — the runtime that turns a resolved View Definition into
 * a page (the engine, the layout system and the real sections).
 */

export { EntityViewRoute } from './EntityViewRoute';
export { ViewSection, SectionErrorState } from './ViewSection';
export { ContentRegion, EmptyContentRegion } from './ContentRegion';
export { IdentityRail } from './IdentityRail';
export { GroupBand } from './GroupBand';
export { JumpBar } from './JumpBar';
export { PageHeaderRow } from './PageHeaderRow';
export { StackedHeader } from './StackedHeader';
export { EntityBreadcrumb } from './EntityBreadcrumb';
export { HeaderActions } from './HeaderActions';
export { HeaderBadges } from './HeaderBadges';
export { KeyArt } from './KeyArt';
export { buildAncestryCrumbs, selectAncestryChain, truncateCrumb } from './ancestry';
export type { AncestryCrumb } from './ancestry';
export {
  DEFAULT_KEY_ART_ASPECT,
  MINIMAP_ASPECT_CLASS,
  STACKED_HEADER_METADATA_KEYS,
  SUBTITLE_SEPARATOR,
  entityMonogram,
  entityStateChips,
  isBreadcrumbEnabled,
  keyArtAspectClass,
  resolveBinding,
  resolveBoundBadges,
  resolveFirstMetadataKey,
  resolveSubtitle,
  resolveThumbnail,
  resolveTitle,
} from './headerBindings';
export type { EntityStateChips, HeaderBadge } from './headerBindings';
export {
  CHANGE_KEY_ART_ACTION_KEY,
  canChangeKeyArt,
  isActionPermitted,
  mapSectionFor,
  shouldRenderGraphLauncher,
} from './headerAffordances';
export {
  ACTION_PLACEMENTS,
  hasAnySlot,
  offeredSlots,
  slotKey,
  slotLabel,
  slotsForPlacement,
  slotsForSection,
} from './actionSlots';
export type { ActionPlacement } from './actionSlots';
export {
  EXECUTION_STATUS_ROUTE,
  LAUNCH_SOURCE,
  buildLaunchInput,
  executionStatusHref,
} from './workflowLaunch';
export type { LaunchContext, LaunchTarget, WorkflowLaunchInput } from './workflowLaunch';
export { WorkflowActionsMenu } from './WorkflowActionsMenu';
export { WorkflowLaunchStatus } from './WorkflowLaunchStatus';
export { useWorkflowLaunch } from './useWorkflowLaunch';
export type { LaunchOutcome, WorkflowLaunchController } from './useWorkflowLaunch';
export {
  EntityTypeChip,
  IDENTITY_TINT_ALPHA,
  humanizeSlug,
  identityGradientStyle,
  identitySurface,
  resolveEntityIdentity,
  useEntityIdentity,
  useEntityIdentityResolver,
} from './identity';
export type { EntityIdentity, IdentitySurface } from './identity';
export { keyArtDisabledMessage, useHeaderModel } from './useHeaderModel';
export type { HeaderModel } from './useHeaderModel';
export { LazySection, EAGER_SECTION_COUNT } from './LazySection';
export {
  COMPONENT_REGISTRY,
  COMPONENT_KEYS,
  isRegisteredComponent,
  resolveComponent,
} from './registry';
export { SectionStub, MissingComponentSection } from './SectionPlaceholders';
export type { ViewComponent, ViewComponentProps } from './componentContract';
// The page-level surface channel — deliberately NOT a widening of
// `ViewComponentProps`, which stays frozen for the other eleven components.
export { ViewSurfaceProvider, useViewSurface } from './ViewSurfaceContext';
export type { AssetPickerTarget, GraphLaunchState, ViewSurface } from './ViewSurfaceContext';
// The metadata sections — the first two registry keys to become real.
export {
  EditableField,
  EntityAssetPickerPanel,
  EntityVersionHistoryPanel,
  FieldGroupSection,
  MetadataCard,
  MetadataTableSection,
  activeVersionOf,
  candidateVersionOf,
  displayedVersion,
  fieldsBinding,
  isFieldEditAffordanceOffered,
  isGateHeldCandidate,
  isInlineEditingEnabled,
  keyArtWriteField,
  keyArtWriteTarget,
  fieldGroupNamespace,
  looseFieldValue,
  looseMetadataFields,
  namespaceBinding,
  namespaceValues,
  provenanceOf,
  sectionFieldEntries,
  useNamespaceFieldWriter,
  versionAuthorLabel,
  versionCountOf,
  versionsNewestFirst,
  splitTableEntries,
} from './metadata';
export type {
  KeyArtWriteTarget,
  MetadataFieldEntry,
  MetadataProvenanceLine,
  NamespaceWriteOutcome,
} from './metadata';
// The relationship sections — four more registry keys become real.
export {
  CounterpartLink,
  EDGE_TAG_MAX_LENGTH,
  EdgeValue,
  HierarchyCardsSection,
  RELATIONSHIP_PAGE_SIZE,
  RELATIONSHIP_PREVIEW_DEFAULTS,
  RelationshipCount,
  RelationshipEmpty,
  RelationshipFooter,
  RelationshipListSection,
  RelationshipPending,
  RelationshipProvenance,
  RelationshipTableSection,
  RelationshipUnbound,
  SECTION_SORT_FIELDS,
  SEQUENCE_STRIP_DIRECTIONS,
  SequenceStripSection,
  classifyEdgeValue,
  counterpartTitle,
  counterpartTypeLabels,
  counterpartTypeSlugs,
  decideDirection,
  edgeColumns,
  edgeValueOf,
  hierarchyCards,
  isTombstone,
  overflowFooter,
  previewKindOfListRenderer,
  relationshipPreviewSize,
  relationshipProfileOf,
  rendererOf,
  resetRelationshipSectionWarnings,
  resolveDirection,
  resolveSort,
  useRelationshipSection,
} from './relationships';
export type {
  DirectionContext,
  DirectionDecision,
  EdgeCell,
  EdgeColumn,
  EdgeDirection,
  EdgeValueKind,
  HierarchyCard,
  OverflowFooter,
  RelationshipPreviewKind,
  RelationshipRenderer,
  RelationshipSectionOptions,
  RelationshipSectionState,
  ResolvedSort,
} from './relationships';
// The asset sections — the last two data-driven registry keys of the
// read half become real. `overflowFooter` is the relationship one, re-exported above, not a second copy.
export {
  ASSET_ASPECT_CLASSES,
  ASSET_GLYPHS,
  ASSET_PAGE_SIZE,
  ASSET_PREVIEW_DEFAULTS,
  ASSET_TYPE_CHIPS,
  ASSET_WIRE_TYPES,
  AssetCount,
  AssetEmpty,
  AssetFilterChips,
  AssetFilteredEmpty,
  AssetFooter,
  AssetGallerySection,
  AssetGlyph,
  AssetLink,
  AssetPending,
  AssetSectionChrome,
  AssetSectionEmptyState,
  AssetTableSection,
  AssetTile,
  DEFAULT_ASSET_ASPECT,
  DEFAULT_SECTION_DENSITY,
  MAX_PAGE_SIZE,
  activeFilterParams,
  assetAspectClass,
  densityOf,
  assetChipCount,
  assetKindOf,
  assetPageSize,
  assetPreviewSize,
  assetThumbnail,
  assetTitle,
  assetTypeGlyphKey,
  chipAssetType,
  entityHasNoAssets,
  initialAssetTypeChip,
  isAssetTombstone,
  isFilteredActive,
  resetAssetSectionWarnings,
  savedFilterChips,
  useAssetSection,
} from './assets';
export type {
  ActiveAssetFilter,
  AssetGlyphKey,
  AssetSavedFilterChip,
  AssetSectionKind,
  AssetSectionOptions,
  AssetSectionState,
  AssetTypeChip,
  DroppedSavedFilter,
  PredicateScalar,
  SavedFilterChips,
  SavedFilterRefusal,
} from './assets';
// The two dashed class registers — ONE home for the empty and unbound states the
// asset, relationship, metadata and support chrome all draw.
export { AUTHORING_GAP_CLASS, DESIGNED_EMPTY_CLASS } from './emptyBlocks';
// The support sections — the LAST four registry keys become real, so no
// registered component is `SectionStub` any more.
export {
  COORDINATE_PRECISION,
  GEO_FIELD_TYPES,
  GraphLauncherSection,
  HelpBlockSection,
  MAP_ZOOM,
  MapSection,
  SupportEmptyBlock,
  SupportGapBlock,
  TIMELINE_SCALE_INSET_PCT,
  TIMELINE_SINGLE_MARKER_PCT,
  TimelineSection,
  boundFieldNames,
  clampZoom,
  classifyTimeValue,
  formatCoordinates,
  geoLines,
  geoPointOf,
  helpTextOf,
  isGraphLauncherEnabled,
  isGraphLauncherEnabledFor,
  localCalendarDate,
  resetSupportSectionWarnings,
  resolveObjectBinding,
  timelineMarkers,
  // The map's size preset and the relationship sources.
  DEFAULT_MAP_SIZE,
  MAP_SIZE_PRESETS,
  MAP_TILE_SIZE_CLASS,
  RELATED_PAGE_SIZE_DEFAULT,
  RELATED_PAGE_SIZE_MAX,
  mapSizeOf,
  relatedPageSizeOf,
  relatedPointsOf,
  relationshipTimelineOf,
} from './support';
export type {
  DroppedTimelineBinding,
  GeoLines,
  GeoPoint,
  GeoSource,
  HelpTextContent,
  MapMarker,
  TimeValue,
  TimeValueKind,
  TimelineDropReason,
  TimelineMarker,
  TimelineScale,
} from './support';
// Section linking — the page-scoped link bus and the row
// model the linked sections share.
export {
  KNOWN_EDGE_VOCABULARIES,
  LinkBusProvider,
  categoryFieldOf,
  categoryLegendOf,
  categorySlotOf,
  edgePeriodOf,
  edgeValueLabel,
  isLinkingEnabled,
  isOutsideBrush,
  linkKeyOf,
  sectionLinkKey,
  useLinkBusActions,
  useLinkedBrush,
  useLinkedHover,
} from './linking';
export type { CategorySlot, EdgePeriod, LinkBrush } from './linking';
export {
  ANCHOR_SCROLL_GAP_PX,
  ANCHOR_SCROLL_MARGIN_TOP,
  PAGE_CONTAINER_CLASS,
  JUMP_BAR_BOX,
  JUMP_BAR_HEIGHT_PX,
  JUMP_BAR_HEIGHT_VAR,
  RAIL_MAX_HEIGHT_VAR,
  READER_RAIL_MAX_HEIGHT,
  TOP_CHROME_HEIGHT_PX,
  TOP_CHROME_HEIGHT_VAR,
  anchorScrollStyle,
  groupAnchorId,
  layoutVarsStyle,
  sectionAnchorId,
  stickyTopStyle,
} from './anchors';
export {
  COLUMN_PRESETS,
  columnCount,
  columnsOf,
  contentSectionOrder,
  effectiveSpan,
  effectiveZone,
  groupOf,
  isContentRegionEmpty,
  isRailPlacement,
  partitionSections,
  partitionWithout,
  resolveArrangement,
  resolveRegionColumns,
  shouldRenderJumpBar,
  spanOf,
  zoneOf,
  zonesOf,
  zoneRows,
} from './layout';
export type { LayoutPartition, SectionBand, ZoneRow } from './layout';
export {
  bandChipCounts,
  groupChipCount,
  needsRelationshipCatalog,
  sectionPrimaryCount,
} from './groupCounts';
export type { PrimaryCount } from './groupCounts';
export {
  ASSET_GALLERY_CHROME,
  ASSET_TABLE_CHROME,
  ASSET_TABLE_ROW_HEIGHT,
  RELATIONSHIP_CARDS_SKELETON,
  RELATIONSHIP_LIST_CHROME,
  RELATIONSHIP_TABLE_CHROME,
  RELATIONSHIP_TABLE_ROW_HEIGHT,
  PAYLOAD_WARNING_BYTES,
  SECTION_SKELETONS,
  SKELETON_GRIDS,
  SKELETON_GRID_BASE_CLASS,
  TIMELINE_MARKER_CAP,
  UNKNOWN_COMPONENT_SKELETON,
  definitionPayloadBytes,
  payloadItemCount,
  previewSizeOf,
  resetSectionSkeletonWarnings,
  sectionGridClass,
  sectionPayloadBytes,
  sectionSkeletonHeight,
  sectionSkeletonItemsHeight,
  sectionSkeletonSpec,
} from './sectionSkeletons';
export type { SkeletonGrid, SkeletonItemSource, SkeletonSpec } from './sectionSkeletons';
export { IN_VIEW_ROOT_MARGIN, useInView } from './useInView';
export { SCROLL_SPY_ROOT_MARGIN, scrollSpyRootMargin, useScrollSpy } from './useScrollSpy';
export { scrollBehaviorFor, usePrefersReducedMotion } from '@/hooks/usePrefersReducedMotion';
export {
  markRegionStart,
  markRegionComplete,
  markSectionStart,
  markSectionComplete,
  observeContentRegionLcp,
  trackAssetNavigation,
  trackPivotNavigation,
  trackJumpChip,
  trackResolutionRung,
  trackVersionMismatch,
} from './telemetry';
export type { ViewRegion, ViewTelemetryContext } from './telemetry';
export type {
  ResolvedView,
  ViewActionSlot,
  ViewArrangement,
  ViewComponentKey,
  ViewDefinitionBody,
  ViewGraphConfig,
  ViewGroup,
  ViewGroupPlacement,
  ViewHeader,
  ViewHelpText,
  ViewMapSize,
  ViewPlacement,
  ViewRailPlacement,
  ViewRelationshipProfile,
  ViewRung,
  ViewSavedFilter,
  ViewColumns,
  ViewScope,
  ViewSectionDefaults,
  ViewSectionDefinition,
  ViewSectionStyle,
  ViewSpan,
  ViewTableColumn,
  ViewTableColumnSource,
  ViewZone,
} from './types';

export { BUILT_IN_SECTION_DEFAULTS, resolveSectionFlags } from './sectionFlags';

/**
 * The page composition, shared with the view builder's preview. Exported so
 * the builder draws the reader's own arrangement rather than a second copy of it.
 */
export { ViewComposition } from './ViewComposition';
export type { ViewCompositionProps } from './ViewComposition';
export { useViewComposition, visibleSectionsOf } from './compositionShape';
export type { ViewCompositionContext, ViewCompositionShape } from './compositionShape';
