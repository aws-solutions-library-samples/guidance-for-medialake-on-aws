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
export { TimelineSection } from './TimelineSection';
export { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';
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
