/**
 * useUserLabels — resolve user/team IDs to friendly display names.
 *
 * Every review surface renders people and teams by NAME first (UID only as a
 * tooltip/fallback). One cached lookup feeds all of them: `GET reviews/directory`, which
 * the Reviews service answers for any role that can read reviews. (The admin `users` /
 * `teams` lists it replaces returned 403 for editors, so pickers were empty and names
 * rendered as raw ids.) A failed lookup degrades labels to the raw id and is reported
 * through `usersFailed` / `teamsFailed` so pickers can say why they are empty.
 */

import { useCallback, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, ApiError, type ApiResponse } from '@/shared/api';

/** `GET reviews/directory` — people and teams for pickers and labels. */
export interface UserDirectory {
  users: Array<{ id: string; displayName: string; email: string }>;
  teams: Array<{ id: string; name: string }>;
}

/**
 * Query key of the directory. Equal to the review feature's `reviewCustomKeys.directory()`
 * so both share one cache entry. Kept literal here so shared code never imports a feature.
 */
export const userDirectoryKey = () => ['reviews', 'directory'] as const;

/** People and teams directory. Names change rarely: cached for 10 minutes. */
export function useUserDirectory(options: { enabled?: boolean } = {}) {
  return useQuery<UserDirectory, ApiError>({
    queryKey: userDirectoryKey(),
    queryFn: async () => {
      const response = await api.get<ApiResponse<UserDirectory>>('reviews/directory');
      return response.data;
    },
    enabled: options.enabled ?? true,
    staleTime: 10 * 60 * 1000,
  });
}

export interface UserLabelResolver {
  /** Friendly label for a user id (name → email → raw id). */
  resolveUser: (id: string | null | undefined) => string;
  /** Friendly label for a team id (team name → raw id). */
  resolveTeam: (id: string | null | undefined) => string;
  /** Picker candidates as `{ id, label }` pairs, sorted by name. */
  userOptions: Array<{ id: string; label: string }>;
  teamOptions: Array<{ id: string; label: string }>;
  /** True when the directory lookup failed. */
  usersFailed: boolean;
  /** True when the directory lookup failed (one lookup serves both). */
  teamsFailed: boolean;
  /** True while the directory is loading for the first time. */
  isLoading: boolean;
  /**
   * True once the lookup settled (loaded or failed). Grids that cache cell content can
   * key a remount on this so late-arriving labels still render.
   */
  isReady: boolean;
}

export function useUserLabels(options: { enabled?: boolean } = {}): UserLabelResolver {
  const query = useUserDirectory(options);
  const data = query.data;

  const userMap = useMemo(
    () => new Map((data?.users ?? []).map((u) => [u.id, u.displayName || u.email || u.id])),
    [data]
  );
  const teamMap = useMemo(
    () => new Map((data?.teams ?? []).map((t) => [t.id, t.name || t.id])),
    [data]
  );

  const resolveUser = useCallback(
    (id: string | null | undefined) => (id ? (userMap.get(id) ?? id) : '—'),
    [userMap]
  );
  const resolveTeam = useCallback(
    (id: string | null | undefined) => (id ? (teamMap.get(id) ?? id) : '—'),
    [teamMap]
  );

  const userOptions = useMemo(
    () => Array.from(userMap, ([id, label]) => ({ id, label })),
    [userMap]
  );
  const teamOptions = useMemo(
    () => Array.from(teamMap, ([id, label]) => ({ id, label })),
    [teamMap]
  );

  return {
    resolveUser,
    resolveTeam,
    userOptions,
    teamOptions,
    usersFailed: query.isError,
    teamsFailed: query.isError,
    isLoading: query.isLoading,
    isReady: query.isSuccess || query.isError,
  };
}
