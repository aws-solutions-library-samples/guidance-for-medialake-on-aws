// Upload feature public exports

// Components
export { UploadDropzone } from './components/UploadDropzone';
export { UploadFileList } from './components/UploadFileList';
export { UploadButton } from './components/UploadButton';
export { UploadModal } from './components/UploadModal';
export { UploadTray } from './components/UploadTray';
export {
  UploadManagerProvider,
  useUploadManager,
  useUploadModalControls,
} from './contexts/UploadManagerContext';
export { UploadDestinationPicker } from './components/UploadDestinationPicker';

// Hooks
export { useAssetUpload } from './hooks/useAssetUpload';
export { useUppyInstance } from './hooks/useUppyInstance';
export {
  useUploadTargets,
  useUploadLocations,
  useFavoriteLocation,
  useUploadAccess,
  useSetUploadAccess,
  useConnectorAliases,
} from './hooks/useUploadTargets';
export { UploadAccessControl, ConnectorAliasesAccess } from './components/UploadAccessControl';

// API
export {
  listUploadTargets,
  listUploadLocations,
  addFavoriteLocation,
  removeFavoriteLocation,
  presignPathFor,
  getUploadAccess,
  setUploadAccess,
  listUploadAliases,
} from './api';
export type { UploadAlias } from './api';

// Config
export { ASSET_UPLOAD_CONFIG, validateFile } from './config/upload-configs';

// Types (type-only exports)
export type {
  UploadConfig,
  UploadResult,
  UploadFileState,
  UploadTarget,
  UploadLocation,
  UploadDestination,
  UploadContext,
  UploadAccess,
  UploadAccessMode,
} from './config/types';
export { UPLOAD_ACCESS_MODES } from './config/types';
