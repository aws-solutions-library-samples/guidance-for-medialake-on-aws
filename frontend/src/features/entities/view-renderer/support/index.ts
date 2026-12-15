/**
 * The support sections — the LAST four registry keys stop being
 * `SectionStub`: `timeline`, `map`, `graph-launcher` and `help-block`.
 *
 * With this story every one of the twelve contract component keys resolves to a real
 * component, which `__tests__/registry.conformance.test.ts` now pins directly (no
 * registered value may be `SectionStub`).
 */

export { GraphLauncherSection } from './GraphLauncherSection';
export { HelpBlockSection } from './HelpBlockSection';
export { MapSection } from './MapSection';
export { RelationshipTimeline } from './RelationshipTimeline';
export { TimelineSection } from './TimelineSection';
export { TimelineStrip } from './TimelineStrip';
export { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';
// The map's size preset and marker model.
export {
  DEFAULT_MAP_SIZE,
  MAP_NOMINAL_VIEWPORT,
  MAP_SIZE_PRESETS,
  MAP_TILE_SIZE_CLASS,
  mapSizeOf,
} from './mapSize';
export {
  ANCHOR_MARKER_ID,
  RELATED_PAGE_SIZE_DEFAULT,
  RELATED_PAGE_SIZE_MAX,
  anchorMarkerOf,
  relatedPageSizeOf,
  relatedPointsOf,
} from './mapModel';
export type { MapMarker, RelatedPoints } from './mapModel';
export {
  LANE_INSET_PCT,
  MIN_BAR_PCT,
  createdAtMarkersOf,
  relationshipTimelineOf,
} from './relationshipTimelineModel';
export type {
  LaneItem,
  RelationshipTimelineModel,
  TimelineLane,
  TimelineTick,
} from './relationshipTimelineModel';
export {
  CLUSTER_RADIUS_PX,
  boundsOfPoints,
  clusterPoints,
  fitPoints,
  splitZoomFor,
  worldPixel,
} from './geoExtent';
export type { PointCluster } from './geoExtent';
// `DESIGNED_EMPTY_CLASS` / `AUTHORING_GAP_CLASS` are NOT re-exported here any more:
// they moved to `view-renderer/emptyBlocks.ts`, which is shared with the asset,
// relationship and metadata chrome rather than owned by this story.
export {
  COORDINATE_PRECISION,
  GEO_FIELD_TYPES,
  MAP_ZOOM,
  TIMELINE_SCALE_INSET_PCT,
  TIMELINE_SINGLE_MARKER_PCT,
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
} from './supportSectionModel';
export type {
  DroppedTimelineBinding,
  GeoLines,
  GeoPoint,
  GeoSource,
  HelpTextContent,
  TimeValue,
  TimeValueKind,
  TimelineDropReason,
  TimelineMarker,
  TimelineScale,
} from './supportSectionModel';
