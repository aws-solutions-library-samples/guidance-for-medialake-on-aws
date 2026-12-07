/**
 * Platform face-index management — a platform administrator's view of one tenant's
 * Rekognition collections (tenant-face-indexes spec).
 */

export { FaceIndexesPage } from './components/FaceIndexesPage';
export {
  faceIndexKeys,
  useFaceIndexes,
  useCreateFaceIndex,
  useUpdateFaceIndex,
  useRequestFaceIndexErasure,
  useFaceIndexErasure,
} from './api';
export type {
  FaceIndex,
  FaceIndexList,
  FaceIndexStatus,
  FaceIndexErasure,
  CreateFaceIndexInput,
  UpdateFaceIndexInput,
} from './types';
export { sanitizeIndexSlug, KIND_BEARING_ENTITY_TYPES } from './types';
