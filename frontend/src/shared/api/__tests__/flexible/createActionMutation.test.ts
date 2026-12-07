/**
 * Action Mutation Tests
 *
 * Tests for the (flexible) action mutation factory and URL-building utilities.
 *
 * Semantics under test:
 * - Path params are interpolated into the URL (and URL-encoded).
 * - `action` is optional; when omitted the URL is the resolved path itself.
 * - Non-path variables are the request BODY (never the query string).
 * - Query params are opt-in via `searchParams`.
 * - Methods: POST (default), PUT, PATCH, DELETE.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  createActionMutation,
  extractPathParams,
  buildActionUrl,
  invalidationPatterns,
} from '@/shared/api/createFlexibleActionMutation';

vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    raw: vi.fn(),
  },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';

describe('createActionMutation', () => {
  describe('extractPathParams()', () => {
    it('should extract single path parameter from string template', () => {
      expect(extractPathParams({ id: '123', notify: true }, 'assets/{id}')).toEqual({ id: '123' });
    });

    it('should extract multiple path parameters', () => {
      expect(
        extractPathParams(
          { orgId: 'org-1', teamId: 'team-2', role: 'admin' },
          'orgs/{orgId}/teams/{teamId}'
        )
      ).toEqual({ orgId: 'org-1', teamId: 'team-2' });
    });

    it('should handle missing path parameters', () => {
      expect(extractPathParams({ notify: true }, 'assets/{id}')).toEqual({});
    });

    it('should convert numeric values to strings', () => {
      expect(extractPathParams({ id: 123 }, 'assets/{id}')).toEqual({ id: '123' });
    });

    it('should skip null values', () => {
      expect(extractPathParams({ id: null as unknown as string }, 'assets/{id}')).toEqual({});
    });

    it('should skip undefined values', () => {
      expect(extractPathParams({ id: undefined }, 'assets/{id}')).toEqual({});
    });

    it('should return all variables for function template', () => {
      const variables = { orgId: 'org-1', teamId: 'team-2', extra: 'data' };
      const templateFn = (params: Record<string, unknown>) => `/orgs/${params.orgId}`;
      expect(extractPathParams(variables, templateFn)).toEqual(variables);
    });

    it('should handle template without parameters', () => {
      expect(extractPathParams({ notify: true }, 'assets/search')).toEqual({});
    });
  });

  describe('buildActionUrl()', () => {
    it('builds colon-notation URL with a path param', () => {
      expect(
        buildActionUrl(
          { basePath: 'assets/{id}', action: 'publish', useColonNotation: true },
          { id: '123' }
        )
      ).toBe('assets/123:publish');
    });

    it('builds slash-notation URL (default) with a path param', () => {
      expect(buildActionUrl({ basePath: 'assets/{id}', action: 'archive' }, { id: '123' })).toBe(
        'assets/123/archive'
      );
    });

    it('handles nested path params', () => {
      expect(
        buildActionUrl(
          {
            basePath: 'orgs/{orgId}/functions/{functionId}',
            action: 'invoke',
            useColonNotation: true,
          },
          { orgId: 'org-1', functionId: 'fn-2' }
        )
      ).toBe('orgs/org-1/functions/fn-2:invoke');
    });

    it('does NOT put non-path variables in the query string (they are the body)', () => {
      expect(
        buildActionUrl(
          { basePath: 'assets/{id}', action: 'publish', useColonNotation: true },
          { id: '123', notify: true, reason: 'ready' }
        )
      ).toBe('assets/123:publish');
      expect(
        buildActionUrl({ basePath: 'reviews/{id}', action: 'approve' }, { id: '456', reason: 'ok' })
      ).toBe('reviews/456/approve');
    });

    it('omits the action segment when no action is given (plain resolved path)', () => {
      expect(
        buildActionUrl(
          { basePath: 'collections/{collectionId}/members/{userId}' },
          { collectionId: 'c1', userId: 'u1' }
        )
      ).toBe('collections/c1/members/u1');
    });

    it('URL-encodes interpolated path-param values', () => {
      expect(
        buildActionUrl(
          { basePath: 'permissions/{id}/teams/{teamName}' },
          { id: 'ps1', teamName: 'A B/C' }
        )
      ).toBe('permissions/ps1/teams/A%20B%2FC');
    });

    it('appends opt-in searchParams as a query string', () => {
      expect(
        buildActionUrl(
          {
            basePath: 'assets/{id}',
            action: 'publish',
            useColonNotation: true,
            searchParams: (v: { id: string; notify?: boolean }) => ({ notify: v.notify }),
          },
          { id: '123', notify: true }
        )
      ).toBe('assets/123:publish?notify=true');
    });

    it('strips a leading slash from basePath', () => {
      expect(
        buildActionUrl(
          { basePath: '/assets/{id}', action: 'publish', useColonNotation: true },
          { id: '123' }
        )
      ).toBe('assets/123:publish');
    });

    it('handles basePath without parameters', () => {
      expect(buildActionUrl({ basePath: 'assets', action: 'batch' }, {})).toBe('assets/batch');
    });

    it('resolves function templates', () => {
      expect(
        buildActionUrl(
          {
            basePath: (params: Record<string, unknown>) =>
              `/models/${params.provider}/${params.modelId}`,
            action: 'invoke',
            useColonNotation: true,
          },
          { provider: 'openai', modelId: 'gpt-4' }
        )
      ).toBe('models/openai/gpt-4:invoke');
    });
  });

  describe('createActionMutation() factory', () => {
    beforeEach(() => {
      vi.clearAllMocks();
    });

    it('should create mutation hook factory', () => {
      const usePublishAsset = createActionMutation<{ id: string }, { id: string }>({
        name: 'PublishAsset',
        basePath: 'assets',
        action: 'publish',
      });
      expect(typeof usePublishAsset).toBe('function');
    });

    it('allows omitting the action (plain method on the resolved path)', () => {
      expect(() =>
        createActionMutation({
          name: 'RemoveMember',
          basePath: 'collections/{collectionId}/members/{userId}',
          method: 'DELETE',
        })
      ).not.toThrow();
    });

    it('should throw on invalid basePath', () => {
      expect(() =>
        createActionMutation({ name: 'Test', basePath: '' as string, action: 'publish' })
      ).toThrow('Invalid basePath');
    });

    it('should accept PUT/PATCH/DELETE methods', () => {
      expect(
        typeof createActionMutation({
          name: 'R',
          basePath: 'a/{id}',
          action: 'replace',
          method: 'PUT',
        })
      ).toBe('function');
      expect(
        typeof createActionMutation({
          name: 'U',
          basePath: 'a/{id}',
          action: 'update',
          method: 'PATCH',
        })
      ).toBe('function');
      expect(typeof createActionMutation({ name: 'D', basePath: 'a/{id}', method: 'DELETE' })).toBe(
        'function'
      );
    });
  });

  describe('request behavior', () => {
    let queryClient: QueryClient;

    function wrapper({ children }: { children: ReactNode }) {
      return createElement(QueryClientProvider, { client: queryClient }, children);
    }

    beforeEach(() => {
      vi.clearAllMocks();
      queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    });

    it('sends no body when the only variable is a path param', async () => {
      vi.mocked(api.post).mockResolvedValue({ data: { ok: true } } as never);
      const usePublish = createActionMutation<unknown, { id: string }>({
        name: 'Publish',
        basePath: 'assets/{id}',
        action: 'publish',
      });
      const { result } = renderHook(() => usePublish(), { wrapper });
      await act(async () => {
        await result.current.mutateAsync({ id: 'a1' });
      });
      expect(api.post).toHaveBeenCalledWith('assets/a1/publish', undefined);
    });

    it('sends non-path variables as the request body (not the query string)', async () => {
      vi.mocked(api.post).mockResolvedValue({ data: { ok: true } } as never);
      const useDuplicate = createActionMutation<unknown, { id: string; name: string }>({
        name: 'Duplicate',
        basePath: 'assets/{id}',
        action: 'duplicate',
      });
      const { result } = renderHook(() => useDuplicate(), { wrapper });
      await act(async () => {
        await result.current.mutateAsync({ id: 'a1', name: 'Copy' });
      });
      expect(api.post).toHaveBeenCalledWith('assets/a1/duplicate', { name: 'Copy' });
    });

    it('issues a DELETE with no body for an all-path-param nested delete', async () => {
      vi.mocked(api.delete).mockResolvedValue(undefined as never);
      const useRemoveMember = createActionMutation<void, { collectionId: string; userId: string }>({
        name: 'RemoveMember',
        basePath: 'collections/{collectionId}/members/{userId}',
        method: 'DELETE',
      });
      const { result } = renderHook(() => useRemoveMember(), { wrapper });
      await act(async () => {
        await result.current.mutateAsync({ collectionId: 'c1', userId: 'u1' });
      });
      expect(api.delete).toHaveBeenCalledWith('collections/c1/members/u1');
    });

    it('runs transformResponse to unwrap the envelope', async () => {
      vi.mocked(api.post).mockResolvedValue({ data: { id: 'a1', status: 'ready' } } as never);
      const usePublish = createActionMutation<{ status: string }, { id: string }>({
        name: 'Publish',
        basePath: 'assets/{id}',
        action: 'publish',
        transformResponse: (r) => (r as { data: { status: string } }).data,
      });
      const { result } = renderHook(() => usePublish(), { wrapper });
      let value: { status: string } | undefined;
      await act(async () => {
        value = await result.current.mutateAsync({ id: 'a1' });
      });
      expect(value).toEqual({ id: 'a1', status: 'ready' });
    });
  });

  describe('invalidationPatterns', () => {
    let queryClient: QueryClient;

    beforeEach(() => {
      queryClient = new QueryClient();
      vi.clearAllMocks();
    });

    it('detailOnly returns the detail key', () => {
      const keys = { detail: (id: string) => ['assets', 'detail', id] };
      expect(invalidationPatterns.detailOnly(keys)(queryClient, { id: '123' })).toEqual([
        ['assets', 'detail', '123'],
      ]);
    });

    it('listsOnly returns the lists key', () => {
      const keys = { lists: () => ['assets', 'list'] };
      expect(invalidationPatterns.listsOnly(keys)(queryClient, {})).toEqual([['assets', 'list']]);
    });

    it('detailAndLists returns both keys', () => {
      const keys = {
        detail: (id: string) => ['assets', 'detail', id],
        lists: () => ['assets', 'list'],
      };
      expect(invalidationPatterns.detailAndLists(keys)(queryClient, { id: '123' })).toEqual([
        ['assets', 'detail', '123'],
        ['assets', 'list'],
      ]);
    });

    it('all returns the all key', () => {
      const keys = { all: ['assets'] };
      expect(invalidationPatterns.all(keys)(queryClient, {})).toEqual([['assets']]);
    });

    it('custom extracts the id via the provided function', () => {
      const keys = {
        detail: (id: string) => ['assets', 'detail', id],
        lists: () => ['assets', 'list'],
      };
      const getKeys = invalidationPatterns.custom(
        keys,
        (vars: { assetId: string }) => vars.assetId
      );
      expect(getKeys(queryClient, { assetId: 'asset-123' })).toEqual([
        ['assets', 'detail', 'asset-123'],
        ['assets', 'list'],
      ]);
    });
  });
});
