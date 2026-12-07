/**
 * Me Feature Module
 *
 * Self-service endpoints for the authenticated user's profile, settings,
 * favorites, and account information.
 */

// Types

export type {
  // Profile
  MeProfile,
  GroupInfo,
  TenantInfo,
  UpdateProfileRequest,
  ProfileUpdateResponse,
  // Settings
  MeSettings,
  AppearanceSettings,
  LocalizationSettings,
  UpdateSettingsRequest,
  // Favorites
  Favorite,
  FavoriteItemType,
  FavoriteMetadata,
  CreateFavoriteRequest,
  // Account
  MeAccount,
  AccountStatus,
  ChangePasswordRequest,
} from './types/me.types';

// Components

export { ProfilePage } from './components/ProfilePage';
export { ProfileHeader } from './components/ProfileHeader';
export { SecurityCard } from './components/SecurityCard';
export { GroupsCard } from './components/GroupsCard';
export { QuickSettingsCard } from './components/QuickSettingsCard';
export { SearchHistoryCard } from './components/SearchHistoryCard';

// Hooks

export {
  // Profile
  useProfile,
  useUpdateProfile,
  // Settings
  useSettings,
  useUpdateSettings,
  // Favorites
  useFavorites,
  useInfiniteFavorites,
  useAddFavorite,
  useRemoveFavorite,
  // Account
  useAccount,
  // Utilities
  invalidateMe,
  prefetchProfile,
} from './api/meHooks';

// Language preference

export { useChangeLanguage, useLanguageSync } from './hooks/useLanguagePreference';

// Search State Hooks (plan C.8)

export {
  useSearchHistory,
  useRecordSearchHistory,
  useDeleteSearchHistoryEntry,
  useClearSearchHistory,
  useSavedSearches,
  useCreateSavedSearch,
  useDeleteSavedSearch,
} from './api/searchStateHooks';

export type {
  SearchHistoryEntry,
  RecordSearchHistoryRequest,
  SavedSearch,
  CreateSavedSearchRequest,
} from './types/me.types';
export { useChangePassword, changePasswordFailure } from './hooks/useChangePassword';
export type { ChangePasswordFailure } from './hooks/useChangePassword';
export { useChangeTimeZone, useTimeZoneSync } from './hooks/useTimeZonePreference';
export { useFavoriteStatus } from './hooks/useFavoriteStatus';
export type { FavoriteStatus } from './hooks/useFavoriteStatus';
