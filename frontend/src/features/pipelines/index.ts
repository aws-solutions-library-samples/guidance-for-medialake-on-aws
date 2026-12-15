/**
 * Pipelines Feature Module
 */

// Types
export type {
  Pipeline,
  PipelineStatus,
  PipelineFilters,
  PipelineConfiguration,
  CreatePipelineInput,
  UpdatePipelineInput,
  Execution,
  ExecutionStatus,
  StepExecution,
  TimelineEntry,
  ErrorClass,
  DocumentRole,
  MediaKind,
  StepDocumentRef,
  StepArtifactRef,
  ProducedKind,
  ProducedComponentRef,
  ProducedAssetRef,
  DLQMessage,
  EnvironmentAlias,
  PipelineAliasesResponse,
  PromotionGuard,
  PromotionPreview,
  VariableOverrideDelta,
  PromotionBlastRadius,
  DefinitionDiff,
} from './types';

// API Hooks
export {
  pipelineKeys,
  usePipelines,
  usePipeline,
  useCreatePipeline,
  useUpdatePipeline,
  useDeletePipeline,
} from './api';
export {
  executionKeys,
  useExecutions,
  useExecution,
  useAssetExecutions,
  useExecutionSnapshot,
  useRetryExecution,
  useResumeExecution,
  useAbortExecution,
  useBatchRetryExecutions,
  type ExecutionSnapshot,
  type BatchRetryResponse,
} from './api/executions';
// Step evidence — logs, documents and cross-step search. Exported from the
// barrel because the replay canvas (a different feature) consumes the SAME
// hooks the execution-detail surface does; one data layer, two surfaces.
export {
  useStepLogs,
  useStepArtifacts,
  useExecutionLogSearch,
  type StepLogLine,
  type StepLogsResponse,
  type UseStepLogsOptions,
  type StepDocument,
  type StepArtifactsResponse,
  type UseStepArtifactsOptions,
  type LogSearchMatch,
  type LogSearchResponse,
} from './api/executions';

// Components
export { PipelineList } from './components/PipelineList';
// Environment truth + guarded promote flow
export { EnvironmentChip, EnvironmentChipRow } from './components/EnvironmentChip';
export { PromotionDiffModal } from './components/PromotionDiffModal';
export {
  usePipelineAliases,
  usePromotionPreview,
  usePromoteAlias,
  type PromoteAliasInput,
  type PromoteAliasResult,
} from './api/promotion';
export { PipelineStatusBadge } from './components/PipelineStatusBadge';
export { DeploymentProgress } from './components/DeploymentProgress';
export { DeploymentConfirmModal } from './components/DeploymentConfirmModal';
export { ExecutionList } from './components/ExecutionList';
export { ExecutionDetail } from './components/ExecutionDetail';
export { RedriveDialog } from './components/RedriveDialog';
export { AbortDialog } from './components/AbortDialog';
export { PipelineRunsDock } from './components/PipelineRunsDock';
export { ExecutionStatusBadge } from './components/ExecutionStatusBadge';
// StatusPill — the net-new 8-state status source of truth that
// replaces ExecutionStatusBadge as consumers migrate (Epics 5–9).
export { StatusPill, type StatusPillProps } from './components/StatusPill';
// Playback coverage — the reconciler's verdict on
// whether recorded history is complete enough to trust deterministic Playback.
export {
  PlaybackCoverageBadge,
  type PlaybackCoverageBadgeProps,
} from './components/PlaybackCoverageBadge';
export { coverageRenderState, isRunTerminal } from './components/playbackCoverageModel';
export { StepTimeline } from './components/StepTimeline';
export {
  NodeIoInspector,
  maskSecrets,
  type StepManifest,
  type StepManifestLoader,
} from './components/NodeIoInspector';
export { useExecutionTimeline } from './api/executions';
export { StepErrorDisplay, type StepErrorDisplayProps } from './components/StepErrorDisplay';
export { StepLogViewer, type StepLogViewerProps } from './components/StepLogViewer';
export { DocumentRenderer, type DocumentRendererProps } from './components/DocumentRenderer';
export { StepInspector, type StepInspectorProps } from './components/StepInspector';
export { AttemptPicker, type AttemptPickerProps } from './components/AttemptPicker';
export { StepInspectorPanel, type StepInspectorPanelProps } from './components/StepInspectorPanel';
export * from './components/stepInspectorModel';
export { ExecutionCostPanel, type ExecutionCostPanelProps } from './components/ExecutionCostPanel';
export {
  useExecutionCost,
  type CostMeter,
  type StepCost,
  type ExecutionCostResponse,
} from './api/executions';
export {
  MediaPreviewModal,
  type MediaPreviewModalProps,
  type PreviewMedia,
} from './components/MediaPreviewModal';
// Produced catalog artifacts. Exported from the barrel because the asset-detail
// Pipelines tab (a different feature) renders the same chips the execution
// surfaces do — one component, three surfaces.
export {
  ProducedAssetChip,
  ProducedAssetList,
  type ProducedAssetChipProps,
  type ProducedAssetListProps,
} from './components/ProducedAssetChip';
export * from './components/producedAssetModel';

// Hooks
export { useDeploymentStatus } from './hooks/useDeploymentStatus';
export { useExecutionWebSocket } from './hooks/useExecutionWebSocket';
export * from './components/redriveDialogModel';
export { AssetPipelinesTab, type AssetPipelinesTabProps } from './components/AssetPipelinesTab';
export * from './components/assetHistoryModel';
export * from './components/runsDockModel';
