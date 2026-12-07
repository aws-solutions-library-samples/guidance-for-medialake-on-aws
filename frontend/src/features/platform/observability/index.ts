/**
 * Platform observability — the band timeline, per-domain health, queue inventory
 * and the failed-message inbox.
 */

// Types
export type {
  CurrentHealthResponse,
  DlqActionResult,
  DlqEvent,
  DlqEventStatus,
  DlqGroup,
  DlqGroupActionResponse,
  DomainHealthResponse,
  HealthIssue,
  HealthSubjectSummary,
  ManagedQueue,
  MarkerKind,
  MetricDatapoint,
  MetricSeries,
  MetricsResponse,
  ObservabilityRange,
  ObservabilitySpan,
  ObservabilityWindow,
  QueueRole,
  QueuesResponse,
  SelfTestCheck,
  SelfTestResponse,
  ServiceDetailResponse,
  ServiceFunction,
  ServiceQueueSeries,
  TimelineMarkerPayload,
  TimelineResponse,
  TimelineRow,
  TimelineSegment,
} from './types';
export { DEFAULT_OBSERVABILITY_WINDOW, OBSERVABILITY_WINDOWS, PLATFORM_ROW_ID } from './types';

// API hooks
export {
  observabilityKeys,
  useCurrentHealth,
  useDiscardDlqEvent,
  useDlqEvent,
  useDlqEvents,
  useDlqGroupAction,
  useDlqGroups,
  useDomainHealth,
  useManagedQueues,
  useObservabilityMetrics,
  useRefreshObservability,
  useReplayDlqEvent,
  useReplayModifiedDlqEvent,
  useRunSelfTest,
  useServiceDetail,
  useTimeline,
  useTimelineMarkers,
} from './api';

// Components
export { BandBadge } from './components/BandBadge';
export { DlqEventDetail } from './components/DlqEventDetail';
export { DlqGroupRow } from './components/DlqGroupRow';
export { DlqInbox } from './components/DlqInbox';
export { DomainDetailPanel } from './components/DomainDetailPanel';
export { ExternalDiagnostics } from './components/ExternalDiagnostics';
export { MetricPanel } from './components/MetricPanel';
export { ObservedAt } from './components/ObservedAt';
export { PlatformTimeline } from './components/PlatformTimeline';
export { QueueTable } from './components/QueueTable';
export { SelfTestPanel } from './components/SelfTestPanel';
export { ServiceDetailPage } from './components/ServiceDetailPage';
export { ServiceDirectory } from './components/ServiceDirectory';
export { ServiceFunctionsPanel } from './components/ServiceFunctionsPanel';
export { ServiceQueuesPanel } from './components/ServiceQueuesPanel';
export { WindowSelector } from './components/WindowSelector';
export { ZoomControls } from './components/ZoomControls';
export { TimeBrushContext } from './components/timeBrushContext';

// Span helpers (window labels and zoomed ranges)
export {
  isRange,
  makeRange,
  searchForSpan,
  spanBounds,
  spanFromSearch,
  validateSpanSearch,
} from './utils/span';
export type { SpanSearch } from './utils/span';
