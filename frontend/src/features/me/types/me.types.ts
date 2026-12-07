/**
 * Me Service Types
 *
 * TypeScript interfaces for the Me Service API endpoints.
 * These match the backend Pydantic models for type safety.
 */

import type { SupportedLanguage } from '@/i18n';

// Profile Types

export interface GroupInfo {
  id: string;
  name: string;
}

export interface TenantInfo {
  id: string;
  name: string;
  isDefault?: boolean;
}

export interface MeProfile {
  userId: string;
  email: string;
  displayName: string;
  avatarUrl?: string | null;
  memberSince?: string | null;
  lastLogin?: string | null;
  mfaEnabled: boolean;
  tenant?: TenantInfo | null;
  groups: GroupInfo[];
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface UpdateProfileRequest {
  displayName: string;
}

export interface ProfileUpdateResponse {
  userId: string;
  displayName: string;
  updatedAt: string;
}

// Settings Types

export interface AppearanceSettings {
  mode: 'dark' | 'light';
  theme: string;
  /** Accessibility/performance: flatter surfaces, less blur, no glow. */
  reduceEffects?: boolean;
  /** Show the "Ask the assistant" box at the bottom of pages. Absent means on. */
  showAgentDock?: boolean;
  /** Which catalogue `theme` comes from; absent on records saved before it was. */
  tier?: 'builtin' | 'custom' | 'admin' | null;
}

export interface LocalizationSettings {
  language: SupportedLanguage;
  /** IANA zone times are shown in; `null` follows the device. Dates follow `language`. */
  timezone: string | null;
}

export type OnboardingTrackStatus = 'pending' | 'in_progress' | 'completed' | 'dismissed';

export interface OnboardingTourProgress {
  status: 'in_progress' | 'completed' | 'dismissed';
  /** Tour content version the status applies to — a newer tour re-offers itself. */
  version: number;
  /** Resume point when a run was interrupted. */
  stepId?: string | null;
  updatedAt?: string | null;
}

/** Per-user state of a getting-started checklist (keyed by checklist id). */
export interface OnboardingChecklistState {
  /** Hidden from the dashboard (still reachable from Help). */
  dismissed?: boolean;
  collapsed?: boolean;
  /** Items the user marked done by hand (ones with no live signal). */
  manual?: Record<string, boolean>;
  updatedAt?: string | null;
}

/** Ids of the sample records this user loaded, so they can be removed exactly. */
export interface OnboardingSampleData {
  loadedAt: string;
  assetIds: string[];
  collectionIds: string[];
  entityIds: string[];
}

export interface OnboardingSettings {
  version: number;
  tours?: Record<string, OnboardingTourProgress>;
  checklists?: Record<string, OnboardingChecklistState>;
  sampleData?: OnboardingSampleData | null;
  /** When the welcome dialog was last answered (shown once per user per tenant). */
  welcomeSeenAt?: string | null;
  /** Section tours the user has already been offered on first visit. */
  offered?: Record<string, boolean>;
  /** The user's own "never show onboarding prompts" switch. */
  promptsDisabled?: boolean;
}

export type SettingsNamespace = 'appearance' | 'localization' | 'onboarding';

export interface MeSettings {
  appearance: AppearanceSettings;
  localization: LocalizationSettings;
  onboarding: OnboardingSettings;
  /**
   * Namespaces the user has saved. The others hold defaults, which a client must not
   * mistake for a choice the user made.
   */
  savedNamespaces?: SettingsNamespace[];
}

export interface UpdateSettingsRequest {
  appearance?: Partial<AppearanceSettings>;
  localization?: Partial<LocalizationSettings>;
  onboarding?: DeepPartial<OnboardingSettings>;
}

/** Recursive partial — onboarding updates may set just one track or field. */
export type DeepPartial<T> = {
  [P in keyof T]?: T[P] extends object ? DeepPartial<T[P]> : T[P];
};

// Favorites Types

export type FavoriteItemType = 'asset' | 'collection' | 'workflow' | 'entity' | 'search';

export interface FavoriteMetadata {
  note?: string | null;
  tags?: string[];
}

export interface Favorite {
  favoriteId: string;
  itemId: string;
  itemType: FavoriteItemType;
  addedAt: string;
  metadata?: FavoriteMetadata | null;
  /**
   * Enriched display fields — NOT returned by the /me/favorites API today.
   * Populated client-side (e.g. via the owning resource APIs) so widgets can
   * render a human-readable name and thumbnail instead of the raw itemId.
   */
  displayName?: string;
  thumbnailUrl?: string;
}

export interface CreateFavoriteRequest {
  itemId: string;
  itemType: FavoriteItemType;
  metadata?: FavoriteMetadata;
}

// Recent Assets Types

export type RecentAssetAction = 'viewed' | 'edited';

/** A recently touched asset from `/me/recent-assets` (newest first, capped). */
export interface RecentAsset {
  assetId: string;
  /** Denormalized display snapshot captured at record time. */
  name: string;
  assetType: string;
  action: RecentAssetAction;
  viewedAt: string;
}

/** Payload for `POST /me/recent-assets` — fired when a user opens/edits an asset. */
export interface RecordRecentAssetRequest {
  assetId: string;
  action?: RecentAssetAction;
  name?: string;
  assetType?: string;
}

// Account Types

export type AccountStatus = 'active' | 'disabled' | 'pending_deletion';

export interface MeAccount {
  status: AccountStatus;
  mfaEnabled: boolean;
  mfaType?: string | null;
  lastLogin?: string | null;
  createdAt?: string | null;
  deletionRequest?: Record<string, unknown> | null;
}

export interface ChangePasswordRequest {
  currentPassword: string;
  newPassword: string;
}

// Search State (plan C.8)

/** One executed search. `executedAt` is ISO-8601 UTC — format client-side. */
export interface SearchHistoryEntry {
  historyId: string;
  query: string;
  profileId?: string | null;
  resultCount?: number | null;
  filters: Record<string, unknown>;
  executedAt: string;
}

export interface RecordSearchHistoryRequest {
  query: string;
  profileId?: string | null;
  resultCount?: number | null;
  filters?: Record<string, unknown>;
}

/** A named, re-runnable search. Personal only in V1. */
export interface SavedSearch {
  savedSearchId: string;
  name: string;
  query: string;
  profileId?: string | null;
  filters: Record<string, unknown>;
  createdAt: string;
  updatedAt?: string | null;
}

export interface CreateSavedSearchRequest {
  name: string;
  query: string;
  profileId?: string | null;
  filters?: Record<string, unknown>;
}
