/**
 * Config Service API Hooks — Admin Themes & Org Theme Policy
 *
 * CRUD hooks for admin themes via `createResourceHooks` factory,
 * plus custom hooks for org theme policy endpoints.
 *
 * All admin endpoints require `{ action: 'manage', subject: 'Setting' }` permission.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, createQueryKeys, createResourceHooks, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import type { AdminTheme, OrgThemePolicy } from '@/config/theme-types';

// Types

/** Filters for listing admin themes */
export interface AdminThemeFilters {
  isPublished?: boolean;
  baseThemeId?: string;
}

/** Input for creating a new admin theme */
export interface CreateAdminThemeInput {
  name: string;
  baseThemeId: string;
  backgroundPresetId: string;
  tokenOverrides: Record<string, string>;
  typography?: {
    displayFont: string;
    bodyFont: string;
    headingWeight: number;
    bodyWeight: number;
  };
  isPublished: boolean;
}

/** Input for updating an existing admin theme */
export interface UpdateAdminThemeInput {
  name?: string;
  baseThemeId?: string;
  backgroundPresetId?: string;
  tokenOverrides?: Record<string, string>;
  typography?: {
    displayFont: string;
    bodyFont: string;
    headingWeight: number;
    bodyWeight: number;
  };
  isPublished?: boolean;
  isDefault?: boolean;
}

/** Input for updating org theme policy */
export interface UpdateOrgThemePolicyInput {
  defaultThemeId?: string;
  defaultColorMode?: string;
  /** Org default for the "Reduce effects" setting */
  defaultReduceEffects?: boolean;
  lockedPrimaryColor?: string | null;
  hiddenBuiltInThemes?: string[];
  branding?: OrgThemePolicy['branding'];
}

// Validation

/** CSS color pattern: hex (#rgb, #rrggbb, #rrggbbaa), rgb/rgba, hsl/hsla, named colors */
const CSS_COLOR_RE =
  /^(#[\da-f]{3,8}|rgba?\(\s*[\d.]+%?\s*(,\s*[\d.]+%?\s*){2,3}\)|hsla?\(\s*[\d.]+\s*(,\s*[\d.]+%?\s*){2,3}\)|[a-z]+)$/i;

/** CSS number: integer or decimal, optionally with unit (px, %, em, rem, etc.) */
const CSS_NUMBER_RE = /^-?[\d.]+(%|px|em|rem|vh|vw|deg|s|ms)?$/;

/**
 * Validates that all values in a tokenOverrides record are valid CSS color
 * or number strings. Returns an array of invalid keys (empty = all valid).
 */
export function validateTokenOverrides(overrides: Record<string, string>): string[] {
  const invalid: string[] = [];
  for (const [key, value] of Object.entries(overrides)) {
    if (!CSS_COLOR_RE.test(value) && !CSS_NUMBER_RE.test(value)) {
      invalid.push(key);
    }
  }
  return invalid;
}

// Query Keys

export const adminThemeKeys = createQueryKeys<AdminThemeFilters>('admin-themes');

export const themePolicyKeys = {
  all: ['theme-policy'] as const,
  detail: () => [...themePolicyKeys.all, 'detail'] as const,
};

// Admin Theme CRUD Hooks (via factory)

const adminThemeHooks = createResourceHooks<
  AdminTheme,
  CreateAdminThemeInput,
  UpdateAdminThemeInput,
  AdminThemeFilters
>({
  name: 'AdminTheme',
  basePath: 'config/themes',
  keys: adminThemeKeys,
  staleTime: 60 * 1000, // 1 minute — admin data changes infrequently
  optimisticUpdates: true,
});

/** List all admin themes for the current tenant */
export const useAdminThemesList = adminThemeHooks.useList;

/** Fetch a single admin theme by ID */
export const useAdminThemeDetail = adminThemeHooks.useDetail;

/** Create a new admin theme */
export const useCreateAdminTheme = adminThemeHooks.useCreate;

/** Update an existing admin theme */
export const useUpdateAdminTheme = adminThemeHooks.useUpdate;

/** Delete an admin theme */
export const useDeleteAdminTheme = adminThemeHooks.useDelete;

/** Prefetch an admin theme detail */
export const prefetchAdminTheme = adminThemeHooks.prefetchDetail;

/** Invalidate all admin theme queries */
export const invalidateAdminThemes = adminThemeHooks.invalidateAll;

/** Invalidate admin theme list queries */
export const invalidateAdminThemeLists = adminThemeHooks.invalidateLists;

/** Expose keys for external cache management (e.g., WebSocket handlers) */
export { adminThemeHooks };

// Org Theme Policy Hooks

/**
 * Fetch the current org theme policy.
 * Requires `{ action: 'manage', subject: 'Setting' }` permission.
 */
export function useOrgThemePolicyQuery() {
  return useQuery<OrgThemePolicy>({
    queryKey: themePolicyKeys.detail(),
    queryFn: async () => {
      const response = await api.get<ApiResponse<OrgThemePolicy>>('config/theme-policy');
      return response.data;
    },
    staleTime: 2 * 60 * 1000, // 2 minutes
  });
}

/**
 * Update the org theme policy.
 * Requires `{ action: 'manage', subject: 'Setting' }` permission.
 *
 * On success, invalidates the policy cache and admin theme lists
 * (since policy changes may affect theme visibility).
 */
export function useUpdateOrgThemePolicy() {
  const queryClient = useQueryClient();

  return useMutation<OrgThemePolicy, Error, UpdateOrgThemePolicyInput>({
    mutationFn: async (data) => {
      const response = await api.put<ApiResponse<OrgThemePolicy>>('config/theme-policy', data);
      return response.data;
    },
    onSuccess: (updatedPolicy) => {
      queryClient.setQueryData(themePolicyKeys.detail(), updatedPolicy);
      // Policy changes may affect which themes are visible
      queryClient.invalidateQueries({ queryKey: adminThemeKeys.lists() });
      logger.info('[ThemePolicy] Updated', {
        defaultThemeId: updatedPolicy.defaultThemeId,
      });
    },
    onError: (error) => {
      logger.error('[ThemePolicy] Update failed', { error });
    },
  });
}

// Custom Action Hooks

/**
 * Set an admin theme as the org default.
 * Convenience wrapper that updates the org theme policy's `defaultThemeId`.
 */
export function useSetDefaultAdminTheme() {
  const queryClient = useQueryClient();

  return useMutation<OrgThemePolicy, Error, string>({
    mutationFn: async (themeId: string) => {
      const response = await api.put<ApiResponse<OrgThemePolicy>>('config/theme-policy', {
        defaultThemeId: themeId,
      });
      return response.data;
    },
    onSuccess: (updatedPolicy) => {
      queryClient.setQueryData(themePolicyKeys.detail(), updatedPolicy);
      queryClient.invalidateQueries({ queryKey: adminThemeKeys.lists() });
      logger.info('[ThemePolicy] Default theme set', {
        defaultThemeId: updatedPolicy.defaultThemeId,
      });
    },
    onError: (error) => {
      logger.error('[ThemePolicy] Set default failed', { error });
    },
  });
}
