/**
 * Integration API Hooks
 *
 * React Query hooks for integration CRUD operations and custom actions.
 * Uses the unified API client and resource hooks factory.
 */

import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  createResourceHooks,
  createQueryKeys,
  createFlexibleActionMutation,
  api,
  type ApiResponse,
  type ApiItemsResponse,
  type CursorPagination,
} from '@/shared/api';
import { oauthRedirectUri } from '../oauth';
import type {
  Integration,
  IntegrationFilters,
  CreateIntegrationInput,
  UpdateIntegrationInput,
  ConnectionTestResult,
  RotationResult,
} from '../types';

// Query Keys

export const integrationKeys = createQueryKeys<IntegrationFilters>('integrations');

// CRUD Hooks (via factory)

const hooks = createResourceHooks<
  Integration,
  CreateIntegrationInput,
  UpdateIntegrationInput,
  IntegrationFilters
>({
  name: 'Integration',
  basePath: 'integrations',
  keys: integrationKeys,
  keyField: 'integrationId',
  staleTime: 30_000,
  optimisticUpdates: true,
});

export const useIntegrations = hooks.useList;
export const useIntegration = hooks.useDetail;
export const useCreateIntegration = hooks.useCreate;
export const useUpdateIntegration = hooks.useUpdate;
export const useDeleteIntegration = hooks.useDelete;

// Custom Action Mutations

/**
 * Test connectivity for an integration.
 * POST integrations/:id/test
 */
export const useTestConnection = createFlexibleActionMutation<ConnectionTestResult, { id: string }>(
  {
    name: 'TestConnection',
    basePath: 'integrations/{id}',
    action: 'test',
    transformResponse: (response) => (response as ApiResponse<ConnectionTestResult>).data,
    invalidateKeys: (_queryClient, { id }) => [[...integrationKeys.detail(id)]],
  }
);

/**
 * Rotate credentials for an integration.
 * POST integrations/:id/rotate  (body: { credentials })
 */
export const useRotateCredentials = createFlexibleActionMutation<
  RotationResult,
  { id: string; credentials: Record<string, string> }
>({
  name: 'RotateCredentials',
  basePath: 'integrations/{id}',
  action: 'rotate',
  transformResponse: (response) => (response as ApiResponse<RotationResult>).data,
  invalidateKeys: (_queryClient, { id }) => [
    [...integrationKeys.detail(id)],
    [...integrationKeys.lists()],
  ],
});

// OAuth sign-in

/** Where to send the browser to sign in to the provider. */
export interface OAuthSignInStart {
  authorizeUrl: string;
  expiresAt: string;
}

/** The provider account that signed in. */
export interface OAuthSignInResult {
  integrationId: string;
  account: { id: string; login: string } | null;
  tokenExpiresAt: string;
}

/**
 * Start a sign-in for an integration.
 * POST integrations/:id/oauth/authorize  (body: { redirectUri })
 */
export function useStartOAuthSignIn() {
  return useMutation({
    mutationFn: async ({ id }: { id: string }) =>
      (
        await api.post<ApiResponse<OAuthSignInStart>>(`integrations/${id}/oauth/authorize`, {
          redirectUri: oauthRedirectUri(),
        })
      ).data,
  });
}

/**
 * Finish a sign-in with the one-time code and state the provider sent back.
 * POST integrations/oauth/complete  (body: { code, state })
 */
export function useCompleteOAuthSignIn() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ code, state }: { code: string; state: string }) =>
      (
        await api.post<ApiResponse<OAuthSignInResult>>('integrations/oauth/complete', {
          code,
          state,
        })
      ).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [...integrationKeys.all] }),
  });
}

// Audit Log Hook

/** One page of the credential audit trail. */
interface AuditPage {
  items: unknown[];
  nextCursor: string | null;
  hasMore: boolean;
}

/**
 * Fetch the audit trail for an integration, one cursor page at a time.
 *
 * `GET integrations/:id/audit` is cursor-paginated server-side (default page size
 * 50). This previously read `data.items` from a single request and discarded the
 * cursor, so the UI rendered the first page as though it were the whole trail —
 * silently truncating an audit surface, where "there is nothing after this" and
 * "we stopped asking" mean very different things.
 */
export function useIntegrationAudit(integrationId: string | null | undefined) {
  return useInfiniteQuery({
    queryKey: [...integrationKeys.detail(integrationId ?? ''), 'audit'],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      const search = new URLSearchParams();
      if (pageParam) search.set('cursor', pageParam);
      const query = search.toString();
      const response = await api.get<
        ApiItemsResponse<unknown> & {
          data: { pagination?: CursorPagination };
        }
      >(`integrations/${integrationId}/audit${query ? `?${query}` : ''}`);
      return {
        items: response.data.items,
        nextCursor: response.data.pagination?.nextCursor ?? null,
        hasMore: response.data.pagination?.hasMore ?? false,
      } satisfies AuditPage;
    },
    // Both signals must agree. Trusting nextCursor alone would keep requesting when
    // the server says hasMore=false but still echoes a cursor, and the "load more"
    // control would never disappear.
    getNextPageParam: (lastPage: AuditPage) =>
      lastPage.hasMore && lastPage.nextCursor ? lastPage.nextCursor : undefined,
    enabled: !!integrationId,
    staleTime: 30_000,
  });
}
