/**
 * Users Service Admin API Hooks
 *
 * Custom React Query hooks. The users-admin list caches the raw list response
 * and hand-rolls its paging, which doesn't fit the standard
 * `createResourceHooks` factory — so the CRUD mutations instead apply optimistic
 * list-cache updates via the shared optimistic helpers (so the acting admin sees
 * their own create/update/delete immediately and the list reconciles with the
 * server after the projection SLA). The action and batch hooks do the same from
 * each write's response: they patch the acting admin's list rows and the user's
 * detail cache at once, then reconcile after the delay rather than refetching
 * the list immediately, because the list is served from an eventually
 * consistent index that can still return the pre-write row. Plus lookup hooks
 * for tenants/teams.
 */

import {
  keepPreviousData,
  type QueryClient,
  useQuery,
  useMutation,
  useQueryClient,
  useInfiniteQuery,
  type InfiniteData,
} from '@tanstack/react-query';
import {
  api,
  createFlexibleActionMutation,
  insertEntityIntoLists,
  patchEntityInLists,
  removeEntityFromLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
  type ApiResponse,
  type ApiItemsResponse,
  type ApiListResponse,
} from '@/shared/api';
import type { OptimisticContext } from '@/shared/api/types';
import type {
  UserDetail,
  CreateUserInput,
  UpdateUserInput,
  UserSummary,
  UserTeam,
  BatchResult,
  AvailableTenant,
  AvailableTeam,
} from '../types/users.types';
import { userAdminKeys } from './userKeys';

// Query Hooks

/**
 * Rows fetched per cursor page for the tenant users grid.
 *
 * Matches the API's own default (`_page_size` in `admin_users.py`) and its 100
 * cap. Deliberately larger than one screenful so the virtualizer's prefetch
 * window sits inside a page rather than past its end — otherwise the first page
 * triggers the second immediately and every screen costs two requests.
 */
export const USERS_PAGE_SIZE = 50;

/**
 * One page of the caller tenant's users.
 *
 * Pickers that cannot load every user pass `q` (server-side substring search
 * over name and email) so a person past the first page is still findable.
 */
export function useUsers(params?: { pageSize?: number; q?: string }) {
  const q = params?.q?.trim() || undefined;
  return useQuery({
    queryKey: userAdminKeys.list({ pageSize: params?.pageSize, q } as Record<string, unknown>),
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const searchParams = new URLSearchParams();
      if (params?.pageSize) searchParams.set('pageSize', String(params.pageSize));
      if (q) searchParams.set('q', q);
      const qs = searchParams.toString();
      const url = qs ? `users?${qs}` : 'users';
      const response = await api.get<ApiListResponse<UserSummary>>(url);
      return response;
    },
    staleTime: 30 * 1000,
  });
}

/** Upper bound on pages `useAllTenantUsers` reads (100 users each). */
export const ALL_TENANT_USERS_MAX_PAGES = 10;

/**
 * Every user in the caller's tenant, following the cursor (bounded).
 *
 * For lookups that must resolve ANY user id to a name (labels, pickers without
 * a search box). Reading only the first page labelled everyone past it with a
 * raw id and left them unpickable. Returns the list-response shape `useUsers`
 * returns, so callers read `data.data.items` either way; `truncated` reports
 * when the bound was hit.
 */
export function useAllTenantUsers(options?: { enabled?: boolean }) {
  return useQuery({
    enabled: options?.enabled ?? true,
    queryKey: [...userAdminKeys.lists(), 'all'],
    queryFn: async () => {
      const items: UserSummary[] = [];
      let cursor: string | undefined;
      let truncated = false;
      for (let page = 0; page < ALL_TENANT_USERS_MAX_PAGES; page += 1) {
        const params = new URLSearchParams({ pageSize: '100' });
        if (cursor) params.set('cursor', cursor);
        const response = await api.get<ApiListResponse<UserSummary>>(`users?${params.toString()}`);
        items.push(...response.data.items);
        const { hasMore, nextCursor } = response.data.pagination;
        cursor = hasMore ? (nextCursor ?? undefined) : undefined;
        if (!cursor) break;
        if (page === ALL_TENANT_USERS_MAX_PAGES - 1) truncated = true;
      }
      return { data: { items }, truncated };
    },
    staleTime: 60 * 1000,
  });
}

/**
 * Platform-admin GLOBAL user list — users across ALL tenants.
 * Gated server-side by `platform.users:list`; a tenant admin is denied. Each row
 * carries its `tenantId` so the platform view shows which tenant a user is in.
 */
export function useGlobalUsers(params?: { pageSize?: number; q?: string; enabled?: boolean }) {
  const q = params?.q?.trim().toLowerCase() || undefined;
  return useQuery({
    enabled: params?.enabled ?? true,
    queryKey: userAdminKeys.custom('global', JSON.stringify({ pageSize: params?.pageSize, q })),
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const searchParams = new URLSearchParams();
      if (params?.pageSize) searchParams.set('pageSize', String(params.pageSize));
      // Email PREFIX search across every tenant (Cognito filter).
      if (q) searchParams.set('q', q);
      const qs = searchParams.toString();
      const url = qs ? `users/global?${qs}` : 'users/global';
      const response = await api.get<ApiListResponse<UserSummary & { tenantId?: string }>>(url);
      return response;
    },
    staleTime: 30 * 1000,
  });
}

/**
 * Cursor-paginated GLOBAL user list for the platform plane.
 *
 * The non-infinite `useGlobalUsers` above returns a single page, which is fine
 * for a count but not for a list that claims to show "every user across all
 * tenants": once `hasMore` was true the remaining users were simply unreachable.
 * The route takes `cursor` and reports `nextCursor`, so this walks it.
 */
export function useGlobalUsersInfinite(options?: { pageSize?: number }) {
  const pageSize = options?.pageSize ?? 50;
  return useInfiniteQuery<
    ApiListResponse<UserSummary & { tenantId?: string }>,
    Error,
    InfiniteData<ApiListResponse<UserSummary & { tenantId?: string }>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: userAdminKeys.custom('global-infinite', String(pageSize)),
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({ pageSize: String(pageSize) });
      if (pageParam) params.set('cursor', pageParam);
      return api.get<ApiListResponse<UserSummary & { tenantId?: string }>>(
        `users/global?${params.toString()}`
      );
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) =>
      lastPage.data.pagination.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
    staleTime: 30 * 1000,
  });
}

/**
 * Cursor-paginated TENANT user list — the settings users grid.
 *
 * `useUsers` above returns a single page and never follows the cursor, so with
 * the API's default page size the settings grid showed the first 20 users and
 * made every user after them unreachable. This walks the cursor instead.
 *
 * Sends the cursor as `cursor`, the convention the rest of the API reads and what
 * the shared `createResourceHooks` factory sends.
 *
 * `q` and `status` are real server params (the list is served from the DynamoDB
 * membership index, which filters on mirrored identity attributes), so they must
 * be part of the query key: a filter change is a different result set, not a
 * client-side narrowing of this one. Filters therefore refetch from page 1,
 * which is also what keeps `hasMore` meaningful.
 */
export function useUsersInfinite(options?: { pageSize?: number; q?: string; status?: string }) {
  const pageSize = options?.pageSize ?? USERS_PAGE_SIZE;
  const q = options?.q?.trim() || undefined;
  // 'ALL' is the UI's "no filter" sentinel; don't send it as a status.
  const status = options?.status && options.status !== 'ALL' ? options.status : undefined;
  return useInfiniteQuery<
    ApiListResponse<UserSummary>,
    Error,
    InfiniteData<ApiListResponse<UserSummary>>,
    readonly unknown[],
    string | undefined
  >({
    // Keyed UNDER `lists()` rather than as a sibling `custom()` namespace, so the
    // existing `invalidateQueries({ queryKey: userAdminKeys.lists() })` in every
    // create/update/delete/enable/disable/batch mutation prefix-matches it. A
    // `custom('infinite', …)` key would sit outside that prefix and silently never
    // be invalidated, leaving the grid on stale rows after every mutation.
    queryKey: [...userAdminKeys.lists(), 'infinite', { pageSize, q, status }],
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({ pageSize: String(pageSize) });
      if (pageParam) params.set('cursor', pageParam);
      if (q) params.set('q', q);
      if (status) params.set('status', status);
      return api.get<ApiListResponse<UserSummary>>(`users?${params.toString()}`);
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) =>
      lastPage.data.pagination.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
    staleTime: 30 * 1000,
  });
}

export function useUser(userId: string) {
  return useQuery({
    queryKey: userAdminKeys.detail(userId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<UserDetail>>(`users/${userId}`);
      return response.data;
    },
    enabled: !!userId,
    staleTime: 60 * 1000,
  });
}

// Lookup Hooks (tenants & teams for create form)

/**
 * Every active tenant, for the PLATFORM create-user tenant picker.
 *
 * Platform authority only: the API refuses tenant admins (they create users in
 * their own tenant and have no picker). Pass `enabled: false` wherever the
 * picker is not shown so a tenant admin never issues a request that 403s.
 */
export function useAvailableTenants(options?: { enabled?: boolean }) {
  return useQuery({
    enabled: options?.enabled ?? true,
    queryKey: userAdminKeys.custom('available-tenants'),
    queryFn: async () => {
      const response =
        await api.get<ApiResponse<{ tenants: AvailableTenant[] }>>('users/available-tenants');
      return response.data.tenants;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/** The caller's tenant's teams (Teams API), for team pickers. */
export function useAvailableTeams() {
  return useQuery({
    queryKey: userAdminKeys.custom('available-teams'),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<AvailableTeam>>('teams', {
        searchParams: { pageSize: 100 },
      });
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

// Mutation Hooks

/**
 * Patch one user in every cached list and in their detail cache.
 *
 * The acting admin sees the write at once; the delayed list reconcile then
 * replaces the patch with what the server returns.
 */
function patchUser(queryClient: QueryClient, userId: string, patch: Partial<UserSummary>) {
  patchEntityInLists<UserSummary>(queryClient, userAdminKeys.lists(), userId, patch, 'userId');
  queryClient.setQueryData<UserDetail>(userAdminKeys.detail(userId), (old) =>
    old ? { ...old, ...patch } : old
  );
}

/** Drop one user from every cached list and drop their detail cache. */
function removeUser(queryClient: QueryClient, userId: string) {
  removeEntityFromLists<UserSummary>(queryClient, userAdminKeys.lists(), userId, 'userId');
  queryClient.removeQueries({ queryKey: userAdminKeys.detail(userId) });
}

/** The ids a batch call applied; failed ids keep their cached rows untouched. */
function succeededIds(result: BatchResult | undefined): string[] {
  return (result?.results ?? []).filter((r) => r.status === 'success').map((r) => r.userId);
}

export function useCreateUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateUserInput) => {
      const response = await api.post<ApiResponse<UserDetail>>('users', input);
      return response.data;
    },
    onSuccess: async (created, input) => {
      // Read-your-writes: insert the new user into the admin list now, then
      // reconcile after the projection SLA instead of invalidating immediately.
      //
      // `POST /users` answers without the names, so the row would show the email
      // where the name goes until the reconcile lands. The names are the ones the
      // admin just typed and the API stored, so fill them from the input.
      const row: UserDetail = {
        ...created,
        givenName: created.givenName ?? input.givenName ?? null,
        familyName: created.familyName ?? input.familyName ?? null,
      };
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      insertEntityIntoLists<UserSummary>(queryClient, userAdminKeys.lists(), row, {
        keyField: 'userId',
      });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

export function useUpdateUser(userId: string) {
  const queryClient = useQueryClient();
  return useMutation<unknown, Error, UpdateUserInput, OptimisticContext<UserSummary>>({
    mutationFn: async (input: UpdateUserInput) => {
      const response = await api.patch<ApiResponse<unknown>>(`users/${userId}`, input);
      return response.data;
    },
    onMutate: async (input) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      const previousLists = snapshotLists(queryClient, userAdminKeys.lists());
      patchEntityInLists<UserSummary>(
        queryClient,
        userAdminKeys.lists(),
        userId,
        input as Partial<UserSummary>,
        'userId'
      );
      return { previousLists };
    },
    onError: (_error, _input, context) => {
      restoreLists(queryClient, context?.previousLists);
    },
    onSuccess: (_result, input) => {
      // The detail drawer shows the new names now, before its refetch lands.
      queryClient.setQueryData<UserDetail>(userAdminKeys.detail(userId), (old) =>
        old ? { ...old, ...input } : old
      );
      void queryClient.invalidateQueries({ queryKey: userAdminKeys.detail(userId) });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

export function useDeleteUser() {
  const queryClient = useQueryClient();
  return useMutation<unknown, Error, string, OptimisticContext<UserSummary>>({
    mutationFn: async (userId: string) => {
      const response = await api.delete<ApiResponse<unknown>>(`users/${userId}`, {
        confirm: true,
      });
      return response.data;
    },
    onMutate: async (userId) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      const previousLists = snapshotLists(queryClient, userAdminKeys.lists());
      removeEntityFromLists<UserSummary>(queryClient, userAdminKeys.lists(), userId, 'userId');
      return { previousLists };
    },
    onError: (_error, _userId, context) => {
      restoreLists(queryClient, context?.previousLists);
    },
    onSuccess: (_result, userId) => {
      queryClient.removeQueries({ queryKey: userAdminKeys.detail(userId) });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

// Action Hooks (enable / disable / reset-password)

/** What `POST /users/{id}/enable` and `/disable` report, from inside the envelope. */
interface EnabledResult {
  userId: string;
  enabled: boolean;
}

const useEnableUserRequest = createFlexibleActionMutation<EnabledResult, { id: string }>({
  name: 'EnableUser',
  basePath: 'users/{id}',
  action: 'enable',
  useColonNotation: false,
  transformResponse: (response) => (response as ApiResponse<EnabledResult>).data,
});

const useDisableUserRequest = createFlexibleActionMutation<EnabledResult, { id: string }>({
  name: 'DisableUser',
  basePath: 'users/{id}',
  action: 'disable',
  useColonNotation: false,
  transformResponse: (response) => (response as ApiResponse<EnabledResult>).data,
});

export function useEnableUser() {
  const queryClient = useQueryClient();
  return useEnableUserRequest({
    onSuccess: async (result, { id }) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      patchUser(queryClient, id, { enabled: result?.enabled ?? true });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

export function useDisableUser() {
  const queryClient = useQueryClient();
  return useDisableUserRequest({
    onSuccess: async (result, { id }) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      patchUser(queryClient, id, { enabled: result?.enabled ?? false });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

/** What `POST /users/{id}/reset-password` reports, from inside its `data` envelope. */
export interface ResetUserPasswordResult {
  userId: string;
  passwordReset: boolean;
  /** True when the user was still pending, so the invitation was re-sent instead. */
  invitationResent: boolean;
}

const useResetUserPasswordRequest = createFlexibleActionMutation<
  ResetUserPasswordResult,
  { id: string }
>({
  name: 'ResetUserPassword',
  basePath: 'users/{id}',
  action: 'reset-password',
  useColonNotation: false,
  // Unwrap the envelope: the page reads `invitationResent` to say which email went
  // out, and on the raw `{ data, meta }` body it was always undefined, so a re-sent
  // invitation was reported as a password reset.
  transformResponse: (response) => (response as ApiResponse<ResetUserPasswordResult>).data,
});

export function useResetUserPassword() {
  const queryClient = useQueryClient();
  return useResetUserPasswordRequest({
    onSuccess: async (result, { id }) => {
      // A reset moves the user to RESET_REQUIRED. A re-sent invitation leaves a
      // pending user pending, so there is nothing to patch.
      if (result && !result.invitationResent) {
        await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
        patchUser(queryClient, id, { userStatus: 'RESET_REQUIRED' });
      }
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

// Batch Operation Hooks

export function useBatchEnableUsers() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userIds: string[]) => {
      const response = await api.post<ApiResponse<BatchResult>>('users/batch/enable', { userIds });
      return response.data;
    },
    onSuccess: async (result) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      for (const id of succeededIds(result)) patchUser(queryClient, id, { enabled: true });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

export function useBatchDisableUsers() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userIds: string[]) => {
      const response = await api.post<ApiResponse<BatchResult>>('users/batch/disable', {
        userIds,
      });
      return response.data;
    },
    onSuccess: async (result) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      for (const id of succeededIds(result)) patchUser(queryClient, id, { enabled: false });
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

export function useBatchDeleteUsers() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userIds: string[]) => {
      const response = await api.post<ApiResponse<BatchResult>>('users/batch/delete', {
        userIds,
        confirm: true,
      });
      return response.data;
    },
    onSuccess: async (result) => {
      await queryClient.cancelQueries({ queryKey: userAdminKeys.lists() });
      for (const id of succeededIds(result)) removeUser(queryClient, id);
      scheduleListReconcile(queryClient, userAdminKeys.lists());
    },
  });
}

// User team membership. Teams owns team membership; these call the Teams API.

/** The user's active teams in the caller's tenant. */
export function useUserTeams(userId: string | null) {
  return useQuery({
    enabled: !!userId,
    queryKey: userAdminKeys.custom('teams', userId ?? ''),
    queryFn: async (): Promise<UserTeam[]> => {
      const response = await api.get<ApiItemsResponse<{ teamId: string; name: string }>>('teams', {
        searchParams: { memberId: userId ?? '' },
      });
      return response.data.items.map((team) => ({ teamId: team.teamId, teamName: team.name }));
    },
    staleTime: 30 * 1000,
  });
}

/** Add the user to each team; reports which team ids failed. */
export function useAddUserToTeams(userId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (teams: string[]) => {
      const outcomes = await Promise.allSettled(
        teams.map((teamId) => api.post(`teams/${encodeURIComponent(teamId)}/members`, { userId }))
      );
      return {
        successful: teams.filter((_, i) => outcomes[i].status === 'fulfilled'),
        failed: teams.filter((_, i) => outcomes[i].status === 'rejected'),
      };
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: userAdminKeys.custom('teams', userId) });
    },
  });
}

export function useRemoveUserFromTeam(userId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (teamId: string) => {
      await api.delete(`teams/${encodeURIComponent(teamId)}/members/${encodeURIComponent(userId)}`);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: userAdminKeys.custom('teams', userId) });
    },
  });
}
