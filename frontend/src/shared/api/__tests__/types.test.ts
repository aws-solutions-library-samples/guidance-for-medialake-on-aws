/**
 * Types Tests
 *
 * Type validation tests for API types.
 */

import { describe, it, expect } from 'vitest';
import type {
  ApiResponse,
  ApiListResponse,
  ApiItemsResponse,
  CursorPagination,
  BaseEntity,
  OwnedEntity,
  CreateInput,
  UpdateInput,
  PaginationParams,
  SortParams,
} from '../types';

describe('API Types', () => {
  describe('ApiResponse', () => {
    it('should accept valid response structure', () => {
      const response: ApiResponse<{ id: string }> = {
        data: { id: 'test-123' },
      };

      expect(response.data.id).toBe('test-123');
    });

    it('should accept response with meta', () => {
      const response: ApiResponse<{ id: string }> = {
        data: { id: 'test-123' },
        meta: {
          correlationId: 'corr-123',
          timestamp: '2024-01-01T00:00:00Z',
          processingTime: 50,
        },
      };

      expect(response.meta?.correlationId).toBe('corr-123');
    });
  });

  describe('ApiListResponse', () => {
    it('should accept valid list response with items and pagination nested in data', () => {
      const response: ApiListResponse<{ id: string }> = {
        data: {
          items: [{ id: 'test-1' }, { id: 'test-2' }],
          pagination: {
            nextCursor: 'next-cursor',
            hasMore: true,
            pageSize: 20,
          },
        },
      };

      expect(response.data.items).toHaveLength(2);
      expect(response.data.pagination.hasMore).toBe(true);
    });

    it('should accept list response with meta', () => {
      const response: ApiListResponse<{ id: string }> = {
        data: {
          items: [{ id: 'test-1' }],
          pagination: {
            nextCursor: null,
            hasMore: false,
            pageSize: 10,
          },
        },
        meta: {
          correlationId: 'corr-456',
          timestamp: '2024-01-01T00:00:00Z',
        },
      };

      expect(response.meta?.correlationId).toBe('corr-456');
      expect(response.data.items).toHaveLength(1);
    });

    it('should accept pagination with null nextCursor', () => {
      const pagination: CursorPagination = {
        nextCursor: null,
        hasMore: false,
        pageSize: 10,
      };

      expect(pagination.pageSize).toBe(10);
      expect(pagination.nextCursor).toBeNull();
    });
  });

  describe('ApiItemsResponse', () => {
    it('should accept valid items response with items nested in data', () => {
      const response: ApiItemsResponse<{ id: string }> = {
        data: {
          items: [{ id: 'item-1' }, { id: 'item-2' }, { id: 'item-3' }],
        },
      };

      expect(response.data.items).toHaveLength(3);
      expect(response.data.items[0].id).toBe('item-1');
    });

    it('should accept empty items array', () => {
      const response: ApiItemsResponse<{ id: string }> = {
        data: {
          items: [],
        },
      };

      expect(response.data.items).toHaveLength(0);
    });

    it('should accept items response with meta', () => {
      const response: ApiItemsResponse<{ name: string }> = {
        data: {
          items: [{ name: 'Alpha' }],
        },
        meta: {
          correlationId: 'corr-789',
          timestamp: '2024-06-15T12:00:00Z',
        },
      };

      expect(response.meta?.correlationId).toBe('corr-789');
      expect(response.data.items[0].name).toBe('Alpha');
    });
  });

  describe('BaseEntity', () => {
    it('should have required fields', () => {
      const entity: BaseEntity = {
        tenantId: 'tenant-456',
        createdAt: '2024-01-01T00:00:00Z',
        updatedAt: '2024-01-02T00:00:00Z',
      };

      expect(entity.tenantId).toBe('tenant-456');
      expect(entity.createdAt).toBe('2024-01-01T00:00:00Z');
    });
  });

  describe('OwnedEntity', () => {
    it('should extend BaseEntity with ownership fields', () => {
      const entity: OwnedEntity = {
        tenantId: 'tenant-456',
        createdAt: '2024-01-01T00:00:00Z',
        updatedAt: '2024-01-02T00:00:00Z',
        ownerId: 'user-789',
        createdBy: 'user-789',
        updatedBy: 'user-012',
      };

      expect(entity.ownerId).toBe('user-789');
      expect(entity.createdBy).toBe('user-789');
    });
  });

  describe('CreateInput', () => {
    it('should omit auto-generated fields', () => {
      interface TestEntity extends BaseEntity {
        assetId: string;
        name: string;
        status: string;
      }

      // With key field parameter, omit the descriptive ID too
      const input: CreateInput<TestEntity, 'assetId'> = {
        name: 'Test',
        status: 'active',
      };

      expect(input.name).toBe('Test');
      expect(input.status).toBe('active');
    });

    it('should keep all non-base fields when no key field specified', () => {
      interface TestEntity extends BaseEntity {
        name: string;
        status: string;
      }

      const input: CreateInput<TestEntity> = {
        name: 'Test',
        status: 'active',
      };

      expect(input.name).toBe('Test');
    });
  });

  describe('UpdateInput', () => {
    it('should make fields optional and require key field', () => {
      interface TestEntity extends BaseEntity {
        assetId: string;
        name: string;
        status: string;
      }

      const input: UpdateInput<TestEntity, 'assetId'> = {
        assetId: 'asset-123',
        name: 'Updated Name',
      };

      expect(input.assetId).toBe('asset-123');
      expect(input.name).toBe('Updated Name');
    });

    it('should default key field to id', () => {
      interface TestEntity extends BaseEntity {
        id: string;
        name: string;
        status: string;
      }

      const input: UpdateInput<TestEntity> = {
        id: 'entity-123',
        name: 'Updated Name',
      };

      expect(input.id).toBe('entity-123');
      expect(input.name).toBe('Updated Name');
    });
  });

  describe('PaginationParams', () => {
    it('should have optional pagination fields', () => {
      const params: PaginationParams = {
        pageSize: 20,
        cursor: 'next-page',
      };

      expect(params.pageSize).toBe(20);
      expect(params.cursor).toBe('next-page');
    });

    it('should allow empty params', () => {
      const params: PaginationParams = {};

      expect(params.pageSize).toBeUndefined();
    });
  });

  describe('SortParams', () => {
    it('should have optional sort fields', () => {
      const params: SortParams = {
        sortBy: 'createdAt',
        sortOrder: 'desc',
      };

      expect(params.sortBy).toBe('createdAt');
      expect(params.sortOrder).toBe('desc');
    });
  });
});
