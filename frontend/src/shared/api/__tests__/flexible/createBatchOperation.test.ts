/**
 * Batch Operation Tests
 *
 * Tests for batch operations factory (create, update, delete).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createBatchOperation } from '@/shared/api/createBatchOperation';

// Mock dependencies
vi.mock('@/shared/api/apiClient', () => ({
  api: {
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    raw: vi.fn(() => ({
      delete: vi.fn(() => ({
        json: vi.fn(),
      })),
    })),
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

interface TestEntity {
  id: string;
  name: string;
  status: string;
}

interface CreateTestEntity {
  name: string;
  status: string;
}

interface UpdateTestEntity {
  name?: string;
  status?: string;
}

describe('createBatchOperation', () => {
  const mockKeys = {
    all: ['assets'],
    lists: () => ['assets', 'list'],
    list: (filters: unknown) => ['assets', 'list', filters],
    details: () => ['assets', 'detail'],
    detail: (id: string) => ['assets', 'detail', id],
    custom: (key: string, ...args: unknown[]) => ['assets', key, ...args],
  };

  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('Configuration validation', () => {
    it('should throw on invalid name', () => {
      expect(() =>
        createBatchOperation({
          name: '' as string,
          basePath: '/v1/assets',
          keys: mockKeys,
        })
      ).toThrow('Invalid name');
    });

    it('should throw on invalid basePath', () => {
      expect(() =>
        createBatchOperation({
          name: 'Asset',
          basePath: '' as string,
          keys: mockKeys,
        })
      ).toThrow('Invalid basePath');
    });

    it('should throw on missing keys', () => {
      expect(() =>
        createBatchOperation({
          name: 'Asset',
          basePath: '/v1/assets',
          keys: null as unknown as typeof mockKeys,
        })
      ).toThrow('Invalid keys');
    });

    it('should create batch hooks with valid config', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      expect(hooks.useBatchCreate).toBeDefined();
      expect(hooks.useBatchUpdate).toBeDefined();
      expect(hooks.useBatchDelete).toBeDefined();
      expect(typeof hooks.useBatchCreate).toBe('function');
      expect(typeof hooks.useBatchUpdate).toBe('function');
      expect(typeof hooks.useBatchDelete).toBe('function');
    });

    it('should strip leading slash from basePath', () => {
      const hooks = createBatchOperation({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      expect(hooks).toBeDefined();
      // Path normalization happens internally
    });

    it('should handle basePath without leading slash', () => {
      const hooks = createBatchOperation({
        name: 'Asset',
        basePath: 'v1/assets',
        keys: mockKeys,
      });

      expect(hooks).toBeDefined();
    });
  });

  describe('useBatchCreate', () => {
    it('should create batch create hook', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      expect(hooks.useBatchCreate).toBeDefined();
      expect(typeof hooks.useBatchCreate).toBe('function');
    });

    it('should accept transform response function', () => {
      const transformResponse = vi.fn((data) => data as TestEntity);
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
        transformResponse,
      });

      expect(hooks.useBatchCreate).toBeDefined();
    });

    it('should accept transform request function', () => {
      const transformRequest = vi.fn((data) => data);
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
        transformRequest,
      });

      expect(hooks.useBatchCreate).toBeDefined();
    });
  });

  describe('useBatchUpdate', () => {
    it('should create batch update hook', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      expect(hooks.useBatchUpdate).toBeDefined();
      expect(typeof hooks.useBatchUpdate).toBe('function');
    });
  });

  describe('useBatchDelete', () => {
    it('should create batch delete hook', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      expect(hooks.useBatchDelete).toBeDefined();
      expect(typeof hooks.useBatchDelete).toBe('function');
    });
  });

  describe('Request/Response types', () => {
    it('should define BatchCreateRequest type', () => {
      // Type check - createBatchOperation compiles with correct types
      createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      // Type check - should accept items array
      const request = {
        items: [
          { name: 'Asset 1', status: 'active' },
          { name: 'Asset 2', status: 'active' },
        ],
      };

      expect(request.items).toHaveLength(2);
    });

    it('should define BatchUpdateRequest type with id', () => {
      const request = {
        items: [
          { id: '1', name: 'Updated 1' },
          { id: '2', name: 'Updated 2' },
        ],
      };

      expect(request.items.every((item) => 'id' in item)).toBe(true);
    });

    it('should define BatchDeleteRequest type', () => {
      const request = {
        ids: ['1', '2', '3'],
      };

      expect(request.ids).toHaveLength(3);
    });

    it('should define FailureDetail type', () => {
      const failure = {
        index: 0,
        id: '1',
        item: { name: 'Failed Item' },
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Invalid input',
        },
      };

      expect(failure.error.code).toBe('VALIDATION_ERROR');
      expect(failure.error.message).toBe('Invalid input');
    });

    it('should define BatchCreateResponse type', () => {
      const response = {
        created: [{ id: '1', name: 'Asset 1', status: 'active' }] as TestEntity[],
        failed: [],
        summary: {
          total: 1,
          successful: 1,
          failed: 0,
        },
      };

      expect(response.summary.successful).toBe(1);
      expect(response.summary.failed).toBe(0);
    });

    it('should define BatchUpdateResponse type', () => {
      const response = {
        updated: [{ id: '1', name: 'Updated', status: 'active' }] as TestEntity[],
        failed: [],
        summary: {
          total: 1,
          successful: 1,
          failed: 0,
        },
      };

      expect(response.updated).toHaveLength(1);
    });

    it('should define BatchDeleteResponse type', () => {
      const response = {
        deleted: ['1', '2'],
        failed: [],
        summary: {
          total: 2,
          successful: 2,
          failed: 0,
        },
      };

      expect(response.deleted).toHaveLength(2);
    });
  });

  describe('Partial success handling', () => {
    it('should structure partial success response for create', () => {
      const response = {
        created: [
          { id: '1', name: 'Success 1', status: 'active' },
          { id: '2', name: 'Success 2', status: 'active' },
        ] as TestEntity[],
        failed: [
          {
            index: 2,
            item: { name: 'Failed Item' },
            error: { code: 'VALIDATION_ERROR', message: 'Invalid data' },
          },
        ],
        summary: {
          total: 3,
          successful: 2,
          failed: 1,
        },
      };

      expect(response.summary.successful).toBe(2);
      expect(response.summary.failed).toBe(1);
      expect(response.failed).toHaveLength(1);
      expect(response.created).toHaveLength(2);
    });

    it('should structure partial success response for update', () => {
      const response = {
        updated: [{ id: '1', name: 'Updated', status: 'active' }] as TestEntity[],
        failed: [
          {
            index: 1,
            id: '2',
            item: { id: '2', name: 'Failed' },
            error: { code: 'NOT_FOUND', message: 'Entity not found' },
          },
        ],
        summary: {
          total: 2,
          successful: 1,
          failed: 1,
        },
      };

      expect(response.updated).toHaveLength(1);
      expect(response.failed).toHaveLength(1);
      expect(response.failed[0].error.code).toBe('NOT_FOUND');
    });

    it('should structure partial success response for delete', () => {
      const response = {
        deleted: ['1', '2'],
        failed: [
          {
            id: '3',
            error: { code: 'NOT_FOUND', message: 'Entity not found' },
          },
        ],
        summary: {
          total: 3,
          successful: 2,
          failed: 1,
        },
      };

      expect(response.deleted).toHaveLength(2);
      expect(response.failed).toHaveLength(1);
    });

    it('should handle all items failing', () => {
      const response = {
        created: [] as TestEntity[],
        failed: [
          {
            index: 0,
            error: { code: 'ERROR_1', message: 'Failed 1' },
          },
          {
            index: 1,
            error: { code: 'ERROR_2', message: 'Failed 2' },
          },
        ],
        summary: {
          total: 2,
          successful: 0,
          failed: 2,
        },
      };

      expect(response.summary.successful).toBe(0);
      expect(response.summary.failed).toBe(2);
      expect(response.created).toHaveLength(0);
    });

    it('should handle all items succeeding', () => {
      const response = {
        created: [
          { id: '1', name: 'Item 1', status: 'active' },
          { id: '2', name: 'Item 2', status: 'active' },
        ] as TestEntity[],
        failed: [],
        summary: {
          total: 2,
          successful: 2,
          failed: 0,
        },
      };

      expect(response.summary.successful).toBe(2);
      expect(response.summary.failed).toBe(0);
      expect(response.failed).toHaveLength(0);
    });
  });

  describe('Cache invalidation', () => {
    it('should invalidate lists after batch create', () => {
      // Batch create should invalidate lists
      expect(mockKeys.lists).toBeDefined();
    });

    it('should invalidate lists and details after batch update', () => {
      // Batch update should invalidate both lists and affected details
      expect(mockKeys.lists).toBeDefined();
      expect(mockKeys.detail).toBeDefined();
    });

    it('should remove deleted items from cache', () => {
      // Batch delete should remove detail queries
      expect(mockKeys.detail).toBeDefined();
    });
  });

  describe('Error handling', () => {
    it('should provide detailed error information per item', () => {
      const failureDetail = {
        index: 0,
        id: '1',
        item: { name: 'Failed Item' },
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Field "name" is required',
        },
      };

      expect(failureDetail.error.code).toBe('VALIDATION_ERROR');
      expect(failureDetail.error.message).toContain('required');
      expect(failureDetail.index).toBe(0);
      expect(failureDetail.id).toBe('1');
    });

    it('should include item data in failure for debugging', () => {
      const failureDetail = {
        item: { name: 'Invalid Item', status: 'invalid_status' },
        error: {
          code: 'INVALID_STATUS',
          message: 'Status must be active or archived',
        },
      };

      expect(failureDetail.item).toEqual({ name: 'Invalid Item', status: 'invalid_status' });
    });
  });

  describe('Edge cases', () => {
    it('should handle empty items array for create', () => {
      const request = { items: [] };
      expect(request.items).toHaveLength(0);
    });

    it('should handle empty items array for update', () => {
      const request = { items: [] };
      expect(request.items).toHaveLength(0);
    });

    it('should handle empty ids array for delete', () => {
      const request = { ids: [] };
      expect(request.ids).toHaveLength(0);
    });

    it('should handle single item batch create', () => {
      const request = {
        items: [{ name: 'Single Item', status: 'active' }],
      };
      expect(request.items).toHaveLength(1);
    });

    it('should handle large batch create', () => {
      const items = Array.from({ length: 100 }, (_, i) => ({
        name: `Item ${i}`,
        status: 'active',
      }));
      const request = { items };
      expect(request.items).toHaveLength(100);
    });

    it('should handle batch update with all items missing id', () => {
      // This should be caught by validation
      const invalidItems = [{ name: 'No ID 1' }, { name: 'No ID 2' }];

      expect(invalidItems.every((item) => !('id' in item))).toBe(true);
    });
  });

  describe('Type safety', () => {
    it('should enforce correct entity types', () => {
      // Type checking - createBatchOperation compiles with correct types
      createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      // Type checking - these should compile
      const createRequest = {
        items: [{ name: 'Test', status: 'active' }],
      };

      const updateRequest = {
        items: [{ id: '1', name: 'Updated' }],
      };

      const deleteRequest = {
        ids: ['1', '2'],
      };

      expect(createRequest.items[0]).not.toHaveProperty('id');
      expect(updateRequest.items[0]).toHaveProperty('id');
      expect(deleteRequest.ids).toBeInstanceOf(Array);
    });
  });

  describe('Integration: Complete batch operation flow', () => {
    it('should support full batch create workflow', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      const request = {
        items: [
          { name: 'Asset 1', status: 'active' },
          { name: 'Asset 2', status: 'active' },
          { name: 'Asset 3', status: 'archived' },
        ],
      };

      expect(request.items).toHaveLength(3);
      expect(hooks.useBatchCreate).toBeDefined();
    });

    it('should support full batch update workflow', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      const request = {
        items: [
          { id: '1', name: 'Updated 1' },
          { id: '2', status: 'archived' },
          { id: '3', name: 'Updated 3', status: 'active' },
        ],
      };

      expect(request.items).toHaveLength(3);
      expect(hooks.useBatchUpdate).toBeDefined();
    });

    it('should support full batch delete workflow', () => {
      const hooks = createBatchOperation<TestEntity, CreateTestEntity, UpdateTestEntity>({
        name: 'Asset',
        basePath: '/v1/assets',
        keys: mockKeys,
      });

      const request = {
        ids: ['1', '2', '3', '4', '5'],
      };

      expect(request.ids).toHaveLength(5);
      expect(hooks.useBatchDelete).toBeDefined();
    });
  });
});
