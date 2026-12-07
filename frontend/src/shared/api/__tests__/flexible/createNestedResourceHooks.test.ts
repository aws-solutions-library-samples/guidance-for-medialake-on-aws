/**
 * Nested Resource Hooks Tests
 *
 * Tests for nested resource hooks factory with parent context.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
  createNestedResourceHooks,
  createNestedQueryKeys,
} from '@/shared/api/createNestedResourceHooks';
import { QueryClient } from '@tanstack/react-query';

// Mock dependencies
vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    debug: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

interface TestMessage {
  id: string;
  content: string;
  sessionId: string;
  createdAt: string;
  updatedAt: string;
  tenantId: string;
}

interface CreateTestMessage {
  content: string;
}

interface UpdateTestMessage {
  content?: string;
}

interface TestFilters {
  status?: string;
  limit?: number;
}

describe('createNestedResourceHooks', () => {
  const messageKeys = {
    all: (parentId: string) => ['chats', 'messages', parentId] as const,
    lists: (parentId: string) => ['chats', 'messages', parentId, 'list'] as const,
    list: (parentId: string, filters: TestFilters) =>
      ['chats', 'messages', parentId, 'list', filters] as const,
    details: (parentId: string) => ['chats', 'messages', parentId, 'detail'] as const,
    detail: (parentId: string, id: string) =>
      ['chats', 'messages', parentId, 'detail', id] as const,
  };

  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('Configuration validation', () => {
    it('should create hooks with valid config', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(hooks.useList).toBeDefined();
      expect(hooks.useInfiniteList).toBeDefined();
      expect(hooks.useDetail).toBeDefined();
      expect(hooks.useCreate).toBeDefined();
      expect(hooks.useUpdate).toBeDefined();
      expect(hooks.useDelete).toBeDefined();
      expect(hooks.prefetchDetail).toBeDefined();
      expect(hooks.invalidateAll).toBeDefined();
      expect(hooks.setDetailData).toBeDefined();
      expect(hooks.keys).toBeDefined();
    });

    it('should accept transform response function', () => {
      const transformResponse = vi.fn((data) => data as TestMessage);
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
        transformResponse,
      });

      expect(hooks).toBeDefined();
    });

    it('should accept transform request function', () => {
      const transformRequest = vi.fn((data) => data);
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
        transformRequest,
      });

      expect(hooks).toBeDefined();
    });

    it('should accept custom staleTime', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
        staleTime: 10 * 60 * 1000, // 10 minutes
      });

      expect(hooks).toBeDefined();
    });

    it('should accept optimisticUpdates flag', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
        optimisticUpdates: false,
      });

      expect(hooks).toBeDefined();
    });

    it('should accept custom defaultPageSize', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
        defaultPageSize: 50,
      });

      expect(hooks).toBeDefined();
    });
  });

  describe('Path template support', () => {
    it('should handle string parent path', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(hooks).toBeDefined();
    });

    it('should handle template parent path with parameters', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: '{orgId}/teams/{teamId}/chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(hooks).toBeDefined();
    });

    it('should handle function parent path', () => {
      const parentPathFn = (params: Record<string, unknown>) => `/orgs/${params.orgId}/chats`;

      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: parentPathFn,
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(hooks).toBeDefined();
    });
  });

  describe('Hook methods', () => {
    it('should provide useList hook', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.useList).toBe('function');
    });

    it('should provide useInfiniteList hook', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.useInfiniteList).toBe('function');
    });

    it('should provide useDetail hook', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.useDetail).toBe('function');
    });

    it('should provide useCreate mutation', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.useCreate).toBe('function');
    });

    it('should provide useUpdate mutation', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.useUpdate).toBe('function');
    });

    it('should provide useDelete mutation', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.useDelete).toBe('function');
    });
  });

  describe('Utility methods', () => {
    it('should provide prefetchDetail utility', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.prefetchDetail).toBe('function');
    });

    it('should provide invalidateAll utility', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.invalidateAll).toBe('function');
    });

    it('should provide setDetailData utility', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(typeof hooks.setDetailData).toBe('function');
    });

    it('should expose keys factory', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(hooks.keys).toBe(messageKeys);
    });
  });

  describe('setDetailData utility', () => {
    it('should call queryClient.setQueryData with correct key', () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();
      const setDataSpy = vi.spyOn(queryClient, 'setQueryData');

      const testData: TestMessage = {
        id: 'msg-1',
        content: 'Hello',
        sessionId: 'sess-1',
        createdAt: '2024-01-01',
        updatedAt: '2024-01-01',
        tenantId: 'tenant-1',
      };

      hooks.setDetailData(queryClient, 'sess-1', 'msg-1', testData);

      expect(setDataSpy).toHaveBeenCalledWith(messageKeys.detail('sess-1', 'msg-1'), testData);
    });
  });

  describe('invalidateAll utility', () => {
    it('should call queryClient.invalidateQueries with correct key', async () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      await hooks.invalidateAll(queryClient, 'sess-1');

      expect(invalidateSpy).toHaveBeenCalledWith({
        queryKey: messageKeys.all('sess-1'),
      });
    });

    it('should throw on missing parentId', async () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();

      await expect(hooks.invalidateAll(queryClient, '' as string)).rejects.toThrow(
        'parentId is required'
      );
    });
  });

  describe('prefetchDetail utility', () => {
    it('should call queryClient.prefetchQuery with correct key', async () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();
      const prefetchSpy = vi.spyOn(queryClient, 'prefetchQuery');

      // Mock the API call to avoid actual network request
      const { api } = await import('@/shared/api/apiClient');
      vi.mocked(api.get).mockResolvedValueOnce({
        success: true,
        data: {
          id: 'msg-1',
          content: 'Test',
          sessionId: 'sess-1',
          createdAt: '2024-01-01',
          updatedAt: '2024-01-01',
          tenantId: 'tenant-1',
        },
      });

      await hooks.prefetchDetail(queryClient, 'sess-1', 'msg-1');

      expect(prefetchSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          queryKey: messageKeys.detail('sess-1', 'msg-1'),
        })
      );
    });

    it('should throw on missing parentId', async () => {
      const hooks = createNestedResourceHooks<
        TestMessage,
        CreateTestMessage,
        UpdateTestMessage,
        TestFilters
      >({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();

      await expect(hooks.prefetchDetail(queryClient, '' as string, 'msg-1')).rejects.toThrow(
        'parentId is required'
      );
    });
  });
});

describe('createNestedQueryKeys', () => {
  it('should create nested query keys factory', () => {
    const keys = createNestedQueryKeys('messages', 'chats');

    expect(keys.all).toBeDefined();
    expect(keys.lists).toBeDefined();
    expect(keys.list).toBeDefined();
    expect(keys.details).toBeDefined();
    expect(keys.detail).toBeDefined();
  });

  it('should generate hierarchical all key', () => {
    const keys = createNestedQueryKeys('messages', 'chats');
    const result = keys.all('sess-123');

    expect(result).toEqual(['chats', 'messages', 'sess-123']);
  });

  it('should generate hierarchical lists key', () => {
    const keys = createNestedQueryKeys('messages', 'chats');
    const result = keys.lists('sess-123');

    expect(result).toEqual(['chats', 'messages', 'sess-123', 'list']);
  });

  it('should generate hierarchical list key with filters', () => {
    const keys = createNestedQueryKeys<TestFilters>('messages', 'chats');
    const filters: TestFilters = { status: 'unread', limit: 10 };
    const result = keys.list('sess-123', filters);

    expect(result).toEqual(['chats', 'messages', 'sess-123', 'list', filters]);
  });

  it('should generate hierarchical details key', () => {
    const keys = createNestedQueryKeys('messages', 'chats');
    const result = keys.details('sess-123');

    expect(result).toEqual(['chats', 'messages', 'sess-123', 'detail']);
  });

  it('should generate hierarchical detail key', () => {
    const keys = createNestedQueryKeys('messages', 'chats');
    const result = keys.detail('sess-123', 'msg-456');

    expect(result).toEqual(['chats', 'messages', 'sess-123', 'detail', 'msg-456']);
  });

  it('should support different resource names', () => {
    const versionKeys = createNestedQueryKeys('versions', 'pipelines');
    const result = versionKeys.all('pipeline-1');

    expect(result).toEqual(['pipelines', 'versions', 'pipeline-1']);
  });

  it('should maintain parent-child relationship in keys', () => {
    const keys = createNestedQueryKeys('comments', 'posts');

    const allKey = keys.all('post-1');
    const listKey = keys.lists('post-1');
    const detailKey = keys.detail('post-1', 'comment-1');

    // All keys should start with parent resource name
    expect(allKey[0]).toBe('posts');
    expect(listKey[0]).toBe('posts');
    expect(detailKey[0]).toBe('posts');

    // All keys should include child resource name
    expect(allKey[1]).toBe('comments');
    expect(listKey[1]).toBe('comments');
    expect(detailKey[1]).toBe('comments');

    // All keys should include parent ID
    expect(allKey[2]).toBe('post-1');
    expect(listKey[2]).toBe('post-1');
    expect(detailKey[2]).toBe('post-1');
  });

  it('should create keys that support cascade invalidation', () => {
    const keys = createNestedQueryKeys('messages', 'chats');

    // When invalidating all('sess-123'), it should cascade to:
    // - lists('sess-123')
    // - detail('sess-123', 'msg-1')
    // - detail('sess-123', 'msg-2')
    // etc.

    const allKey = keys.all('sess-123');
    const listsKey = keys.lists('sess-123');
    const detailKey = keys.detail('sess-123', 'msg-1');

    // Lists key should start with all key
    expect(listsKey.slice(0, 3)).toEqual(allKey);

    // Detail key should start with all key
    expect(detailKey.slice(0, 3)).toEqual(allKey);
  });

  it('should handle empty filter object', () => {
    const keys = createNestedQueryKeys<TestFilters>('messages', 'chats');
    const result = keys.list('sess-123', {});

    expect(result).toEqual(['chats', 'messages', 'sess-123', 'list', {}]);
  });

  it('should preserve filter object reference in key', () => {
    const keys = createNestedQueryKeys<TestFilters>('messages', 'chats');
    const filters: TestFilters = { status: 'unread' };
    const result = keys.list('sess-123', filters);

    expect(result[4]).toBe(filters);
  });
});
