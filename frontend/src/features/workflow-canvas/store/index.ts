// Atomic Selectors (preferred)
export {
  useWorkflowNodes,
  useWorkflowNode,
  useWorkflowEdges,
  useSelectedNodeIds,
  useWorkflowMetadata,
  useWorkflowActions,
  useDeploymentStatus as useWorkflowDeploymentStatus,
  useCurrentVersion,
  useVersionHistory,
  useIsDirty,
  useLastSavedSnapshot,
  useCanUndo,
  useCanRedo,
  // Legacy export for backward compatibility
  useWorkflowStore,
} from './workflowStore';

// Deployment slice — per-pipeline deployment tracking
export {
  useDeploymentStatus,
  useDeploymentSubStage,
  useDeploymentError,
  useTestExecutionArn,
  useTestExecutionId,
  useResourceManifest,
  useDeploymentVersionToken,
  useHasChanges,
  usePipelineDeploymentState,
  useDeploymentActions,
  DEFAULT_DEPLOYMENT_STATE,
  normalizeDeploymentStatus,
} from './deploymentSlice';

export type {
  DeploymentStatusValue,
  DeploymentSubStage,
  DeploymentError,
  ResourceManifestHashes,
  PipelineDeploymentState,
} from './deploymentSlice';
