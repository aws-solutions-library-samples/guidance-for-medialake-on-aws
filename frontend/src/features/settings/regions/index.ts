/**
 * Regions Feature Module
 */

// Types
export type {
  SatelliteType,
  SatelliteStatus,
  SyncStatus,
  SatelliteRecord,
  PrimaryRegionEntry,
  RegionEntry,
  SatelliteHealth,
  AggregateHealth,
  ProxyRegionConfig,
  CreateSatelliteInput,
  UpdateSatelliteInput,
  RegionFilters,
} from './types';

// Components
export { RegionsListPage } from './components';
export { EnableRegionDialog } from './components';
export { DecommissionDialog } from './components';
export { CrossAccountOnboardingDialog } from './components';
export { UpdateRegionsDialog } from './components';
export { ServiceRoutingTab } from './components';

// API Hooks & Keys
export {
  regionKeys,
  regionHealthKeys,
  useRegions,
  useRegion,
  useCreateRegion,
  useUpdateRegion,
  useDeleteRegion,
  useRegionHealth,
  useAggregateHealth,
  useSyncRegion,
  useGenerateTemplate,
  useValidateTrust,
  useRegistration,
  useUpdateRegionsTemplate,
} from './api';
