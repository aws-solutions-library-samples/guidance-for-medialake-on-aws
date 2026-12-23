/**
 * Platform admin hooks for release flags (contract 2.2 and 2.3).
 *
 * `GET config/release-flags` lists every catalog flag with its effective value;
 * `PATCH config/release-flags` stores a value (`true`/`false`) or resets one to its
 * catalog default (`null`). Both need `platform.config:update`; the server answers 403
 * otherwise. Screens read a flag's value with `useReleaseFlag`, never with these.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, createQueryKeys } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';

export const releaseFlagKeys = createQueryKeys('release-flags');

const ADMIN_KEY = releaseFlagKeys.custom('admin');

/** One flag as the admin list returns it (the same shape as an OFREP evaluation). */
export interface ReleaseFlagEntry {
  key: string;
  /** The effective value. */
  value: boolean;
  /** `STATIC` when an admin stored a value, `DEFAULT` when the catalog default applies. */
  reason: 'STATIC' | 'DEFAULT';
  variant: 'on' | 'off';
  metadata: {
    default: boolean;
    owner: string;
    /** `YYYY-MM-DD`, a calendar date with no time. */
    removeBy: string;
    description: string;
  };
}

export interface ReleaseFlagList {
  flags: ReleaseFlagEntry[];
}

/** `true`/`false` stores a value; `null` removes it so the catalog default applies. */
export interface UpdateReleaseFlagsInput {
  flags: Record<string, boolean | null>;
}

export function useReleaseFlagList() {
  return useQuery({
    queryKey: ADMIN_KEY,
    queryFn: async () => {
      const response = await api.get<ApiResponse<ReleaseFlagList>>('config/release-flags');
      return response.data;
    },
  });
}

export function useUpdateReleaseFlags() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateReleaseFlagsInput) => {
      const response = await api.patch<ApiResponse<ReleaseFlagList>>('config/release-flags', input);
      return response.data;
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(ADMIN_KEY, updated);
    },
  });
}
