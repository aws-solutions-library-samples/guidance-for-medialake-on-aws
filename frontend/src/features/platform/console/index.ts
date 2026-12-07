/**
 * Platform service console — read-only preset diagnostics and two free-form query
 * shells (OpenSearch REST / Dev Tools and Neptune openCypher).
 */

// Types
export type {
  ConsoleResult,
  NeptuneQueryRequest,
  OpenSearchQueryRequest,
  PresetTool,
  PresetToolParam,
  S3VectorHit,
  S3VectorIndex,
  S3VectorIndexDetail,
  S3VectorIndexDetailResponse,
  S3VectorsIndexesResponse,
  S3VectorsQueryRequest,
  S3VectorsQueryResult,
  ServiceHealthSummary,
  ServiceId,
} from './types';

// API hooks
export {
  platformConsoleKeys,
  useRunNeptuneQuery,
  useRunOpenSearchQuery,
  useRunPresetTool,
  useRunS3VectorsQuery,
  useS3VectorIndexDetail,
  useS3VectorIndexes,
  useServiceHealth,
  useServiceTools,
} from './api';

// Components
export { CodeEditor } from './components/CodeEditor';
export { CommandConsole } from './components/CommandConsole';
export { ConsolePage } from './components/ConsolePage';
export { KnnStatsPanel } from './components/KnnStatsPanel';
export { PresetToolsPanel } from './components/PresetToolsPanel';
export { ResultViewer } from './components/ResultViewer';
export { S3VectorsPanel } from './components/S3VectorsPanel';
