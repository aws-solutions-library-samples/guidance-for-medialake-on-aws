/**
 * Video Editor Feature - Public API
 *
 * Frontend-only trim-and-assemble editor for video assets. The headless core
 * lives under `lib/`; the MediaLake shell under `components/`.
 */

export { VideoEditorPage } from './components/VideoEditorPage';
export type { VideoEditorPageProps } from './components/VideoEditorPage';
export { StandaloneVideoEditorPage } from './components/StandaloneVideoEditorPage';
export {
  EditorRuntimeProvider,
  useEditorRuntime,
  useEditorState,
  usePreviewState,
  useMediaLakeEditorRuntime,
  useBlankEditorRuntime,
} from './hooks/EditorRuntimeContext';
