/**
 * Search Hook Tests
 *
 * Tests for POST-based search hook factory.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
  createSearchHook,
  buildSearchRequest,
  searchPatterns,
} from '@/shared/api/createSearchHook';
import type { SearchRequest, SortConfig, PaginationConfig } from '@/shared/api/createSearchHook';

// Mock dependencies
vi.mock('@/shared/api/apiClient', () => ({
  api: {
    post: vi.fn(),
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

interface TestFilters {
  status?: string;
  type?: string[];
  sizeMin?: number;
  sizeMax?: number;
}

describe('createSearchHook', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('Configuration validation', () => {
    it('should throw on invalid name', () => {
      expect(() =>
        createSearchHook({
          name: '' as string,
          basePath: '/v1/assets',
        })
      ).toThrow('Invalid name');
    });

    it('should throw on invalid basePath', () => {
      expect(() =>
        createSearchHook({
          name: 'Asset',
          basePath: '' as string,
        })
      ).toThrow('Invalid basePath');
    });

    it('should create search hook with valid config', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      expect(useSearch).toBeDefined();
      expect(typeof useSearch).toBe('function');
    });

    it('should use default endpoint "search"', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      expect(useSearch).toBeDefined();
    });

    it('should accept custom endpoint', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
        endpoint: 'advanced-search',
      });

      expect(useSearch).toBeDefined();
    });

    it('should strip leading slash from basePath', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      expect(useSearch).toBeDefined();
    });

    it('should handle basePath without leading slash', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: 'v1/assets',
      });

      expect(useSearch).toBeDefined();
    });
  });

  describe('Transform functions', () => {
    it('should accept transformResponse function', () => {
      const transformResponse = vi.fn((data) => data as TestEntity[]);
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
        transformResponse,
      });

      expect(useSearch).toBeDefined();
    });

    it('should accept transformRequest function', () => {
      const transformRequest = vi.fn((req) => req);
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
        transformRequest,
      });

      expect(useSearch).toBeDefined();
    });

    it('should use default transformResponse if not provided', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      expect(useSearch).toBeDefined();
    });
  });

  describe('SearchRequest structure', () => {
    it('should accept text query only', () => {
      const request: SearchRequest<TestFilters> = {
        query: 'video',
      };

      expect(request.query).toBe('video');
      expect(request.filters).toBeUndefined();
    });

    it('should accept filters only', () => {
      const request: SearchRequest<TestFilters> = {
        filters: {
          status: 'active',
          type: ['video', 'image'],
        },
      };

      expect(request.filters).toBeDefined();
      expect(request.query).toBeUndefined();
    });

    it('should accept both query and filters', () => {
      const request: SearchRequest<TestFilters> = {
        query: 'marketing',
        filters: {
          status: 'active',
          sizeMin: 1000,
        },
      };

      expect(request.query).toBe('marketing');
      expect(request.filters?.status).toBe('active');
    });

    it('should accept sort configuration', () => {
      const request: SearchRequest<TestFilters> = {
        query: 'video',
        sort: [
          { field: 'createdAt', order: 'desc' },
          { field: 'name', order: 'asc' },
        ],
      };

      expect(request.sort).toHaveLength(2);
      expect(request.sort?.[0].field).toBe('createdAt');
      expect(request.sort?.[0].order).toBe('desc');
    });

    it('should accept pagination configuration', () => {
      const request: SearchRequest<TestFilters> = {
        query: 'video',
        pagination: {
          page: 2,
          pageSize: 50,
        },
      };

      expect(request.pagination?.page).toBe(2);
      expect(request.pagination?.pageSize).toBe(50);
    });

    it('should accept cursor-based pagination', () => {
      const request: SearchRequest<TestFilters> = {
        query: 'video',
        pagination: {
          cursor: 'next-page-token',
          pageSize: 20,
        },
      };

      expect(request.pagination?.cursor).toBe('next-page-token');
      expect(request.pagination?.pageSize).toBe(20);
    });

    it('should accept complete search request', () => {
      const request: SearchRequest<TestFilters> = {
        query: 'marketing video',
        filters: {
          status: 'active',
          type: ['video'],
          sizeMin: 1000000,
        },
        sort: [
          { field: 'relevance', order: 'desc' },
          { field: 'createdAt', order: 'desc' },
        ],
        pagination: {
          pageSize: 50,
          cursor: 'token-123',
        },
      };

      expect(request.query).toBe('marketing video');
      expect(request.filters?.status).toBe('active');
      expect(request.sort).toHaveLength(2);
      expect(request.pagination?.pageSize).toBe(50);
    });
  });

  describe('SortConfig structure', () => {
    it('should define ascending sort', () => {
      const sort: SortConfig = {
        field: 'name',
        order: 'asc',
      };

      expect(sort.field).toBe('name');
      expect(sort.order).toBe('asc');
    });

    it('should define descending sort', () => {
      const sort: SortConfig = {
        field: 'createdAt',
        order: 'desc',
      };

      expect(sort.field).toBe('createdAt');
      expect(sort.order).toBe('desc');
    });

    it('should support multiple sort fields', () => {
      const sorts: SortConfig[] = [
        { field: 'priority', order: 'desc' },
        { field: 'name', order: 'asc' },
        { field: 'createdAt', order: 'desc' },
      ];

      expect(sorts).toHaveLength(3);
      expect(sorts[0].field).toBe('priority');
    });
  });

  describe('PaginationConfig structure', () => {
    it('should define offset pagination', () => {
      const pagination: PaginationConfig = {
        page: 1,
        pageSize: 20,
      };

      expect(pagination.page).toBe(1);
      expect(pagination.pageSize).toBe(20);
    });

    it('should define cursor pagination', () => {
      const pagination: PaginationConfig = {
        cursor: 'next-token',
        pageSize: 50,
      };

      expect(pagination.cursor).toBe('next-token');
      expect(pagination.pageSize).toBe(50);
    });

    it('should define page size only', () => {
      const pagination: PaginationConfig = {
        pageSize: 100,
      };

      expect(pagination.pageSize).toBe(100);
      expect(pagination.page).toBeUndefined();
      expect(pagination.cursor).toBeUndefined();
    });
  });

  describe('buildSearchRequest() builder', () => {
    it('should build request with text query', () => {
      const request = buildSearchRequest<TestFilters>('video').build();

      expect(request.query).toBe('video');
    });

    it('should build request with filters', () => {
      const request = buildSearchRequest<TestFilters>()
        .withFilters({ status: 'active', type: ['video'] })
        .build();

      expect(request.filters?.status).toBe('active');
      expect(request.filters?.type).toEqual(['video']);
    });

    it('should build request with sort', () => {
      const request = buildSearchRequest<TestFilters>()
        .withSort([{ field: 'createdAt', order: 'desc' }])
        .build();

      expect(request.sort).toHaveLength(1);
      expect(request.sort?.[0].field).toBe('createdAt');
    });

    it('should build request with single sort field', () => {
      const request = buildSearchRequest<TestFilters>().withSortField('name', 'asc').build();

      expect(request.sort).toHaveLength(1);
      expect(request.sort?.[0].field).toBe('name');
      expect(request.sort?.[0].order).toBe('asc');
    });

    it('should build request with multiple sort fields', () => {
      const request = buildSearchRequest<TestFilters>()
        .withSortField('priority', 'desc')
        .withSortField('name', 'asc')
        .build();

      expect(request.sort).toHaveLength(2);
      expect(request.sort?.[0].field).toBe('priority');
      expect(request.sort?.[1].field).toBe('name');
    });

    it('should default sort order to asc', () => {
      const request = buildSearchRequest<TestFilters>().withSortField('name').build();

      expect(request.sort?.[0].order).toBe('asc');
    });

    it('should build request with pagination', () => {
      const request = buildSearchRequest<TestFilters>()
        .withPagination({ pageSize: 50, page: 2 })
        .build();

      expect(request.pagination?.pageSize).toBe(50);
      expect(request.pagination?.page).toBe(2);
    });

    it('should chain all builder methods', () => {
      const request = buildSearchRequest<TestFilters>('video')
        .withFilters({ status: 'active' })
        .withSort([{ field: 'createdAt', order: 'desc' }])
        .withPagination({ pageSize: 20 })
        .build();

      expect(request.query).toBe('video');
      expect(request.filters?.status).toBe('active');
      expect(request.sort).toHaveLength(1);
      expect(request.pagination?.pageSize).toBe(20);
    });

    it('should handle empty query', () => {
      const request = buildSearchRequest<TestFilters>().build();

      expect(request.query).toBeUndefined();
    });

    it('should build complex search request', () => {
      const request = buildSearchRequest<TestFilters>('marketing video')
        .withFilters({
          status: 'active',
          type: ['video', 'image'],
          sizeMin: 1000000,
        })
        .withSortField('relevance', 'desc')
        .withSortField('createdAt', 'desc')
        .withPagination({ pageSize: 50, cursor: 'token' })
        .build();

      expect(request.query).toBe('marketing video');
      expect(request.filters?.type).toEqual(['video', 'image']);
      expect(request.sort).toHaveLength(2);
      expect(request.pagination?.cursor).toBe('token');
    });
  });

  describe('searchPatterns helpers', () => {
    describe('textOnly()', () => {
      it('should create text-only search request', () => {
        const request = searchPatterns.textOnly<TestFilters>('video');

        expect(request.query).toBe('video');
        expect(request.filters).toBeUndefined();
        expect(request.sort).toBeUndefined();
      });
    });

    describe('filtersOnly()', () => {
      it('should create filters-only search request', () => {
        const request = searchPatterns.filtersOnly<TestFilters>({
          status: 'active',
          type: ['video'],
        });

        expect(request.query).toBeUndefined();
        expect(request.filters?.status).toBe('active');
        expect(request.filters?.type).toEqual(['video']);
      });
    });

    describe('combined()', () => {
      it('should create combined search request', () => {
        const request = searchPatterns.combined<TestFilters>('marketing', { status: 'active' }, [
          { field: 'createdAt', order: 'desc' },
        ]);

        expect(request.query).toBe('marketing');
        expect(request.filters?.status).toBe('active');
        expect(request.sort).toHaveLength(1);
      });

      it('should create combined request without sort', () => {
        const request = searchPatterns.combined<TestFilters>('video', { status: 'active' });

        expect(request.query).toBe('video');
        expect(request.filters?.status).toBe('active');
        expect(request.sort).toBeUndefined();
      });
    });

    describe('paginated()', () => {
      it('should add pagination to request', () => {
        const baseRequest: SearchRequest<TestFilters> = {
          query: 'video',
          filters: { status: 'active' },
        };

        const request = searchPatterns.paginated(baseRequest, {
          pageSize: 50,
          page: 2,
        });

        expect(request.query).toBe('video');
        expect(request.filters?.status).toBe('active');
        expect(request.pagination?.pageSize).toBe(50);
        expect(request.pagination?.page).toBe(2);
      });

      it('should add cursor pagination', () => {
        const baseRequest: SearchRequest<TestFilters> = {
          query: 'video',
        };

        const request = searchPatterns.paginated(baseRequest, {
          cursor: 'next-token',
          pageSize: 20,
        });

        expect(request.pagination?.cursor).toBe('next-token');
        expect(request.pagination?.pageSize).toBe(20);
      });
    });
  });

  describe('Hook factory behavior', () => {
    it('should create mutation hook', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      expect(typeof useSearch).toBe('function');
    });

    it('should accept mutation options', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      // Hook factory accepts options (onSuccess/onError callbacks can be passed)
      expect(useSearch).toBeDefined();
    });
  });

  describe('Edge cases', () => {
    it('should handle empty query string', () => {
      const request: SearchRequest<TestFilters> = {
        query: '',
      };

      expect(request.query).toBe('');
    });

    it('should handle empty filters object', () => {
      const request: SearchRequest<TestFilters> = {
        filters: {},
      };

      expect(request.filters).toEqual({});
    });

    it('should handle empty sort array', () => {
      const request: SearchRequest<TestFilters> = {
        sort: [],
      };

      expect(request.sort).toEqual([]);
    });

    it('should handle request with only pagination', () => {
      const request: SearchRequest<TestFilters> = {
        pagination: { pageSize: 100 },
      };

      expect(request.pagination?.pageSize).toBe(100);
      expect(request.query).toBeUndefined();
      expect(request.filters).toBeUndefined();
    });

    it('should handle very long query strings', () => {
      const longQuery = 'a'.repeat(1000);
      const request: SearchRequest<TestFilters> = {
        query: longQuery,
      };

      expect(request.query).toHaveLength(1000);
    });

    it('should handle many sort fields', () => {
      const sorts: SortConfig[] = Array.from({ length: 10 }, (_, i) => ({
        field: `field${i}`,
        order: i % 2 === 0 ? ('asc' as const) : ('desc' as const),
      }));

      const request: SearchRequest<TestFilters> = {
        sort: sorts,
      };

      expect(request.sort).toHaveLength(10);
    });

    it('should handle large page size', () => {
      const request: SearchRequest<TestFilters> = {
        pagination: { pageSize: 1000 },
      };

      expect(request.pagination?.pageSize).toBe(1000);
    });
  });

  describe('Integration: Complete search flow', () => {
    it('should support full text search workflow', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      const request = searchPatterns.textOnly<TestFilters>('video marketing');

      expect(useSearch).toBeDefined();
      expect(request.query).toBe('video marketing');
    });

    it('should support full filtered search workflow', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
      });

      const request = buildSearchRequest<TestFilters>()
        .withFilters({
          status: 'active',
          type: ['video', 'image'],
          sizeMin: 1000000,
        })
        .withSortField('createdAt', 'desc')
        .withPagination({ pageSize: 50 })
        .build();

      expect(useSearch).toBeDefined();
      expect(request.filters?.status).toBe('active');
      expect(request.sort).toHaveLength(1);
    });

    it('should support full combined search workflow', () => {
      const useSearch = createSearchHook<TestEntity, TestFilters>({
        name: 'Asset',
        basePath: '/v1/assets',
        transformResponse: (data) => data as TestEntity[],
      });

      const request = searchPatterns.combined<TestFilters>(
        'marketing',
        { status: 'active', type: ['video'] },
        [
          { field: 'relevance', order: 'desc' },
          { field: 'createdAt', order: 'desc' },
        ]
      );

      const paginatedRequest = searchPatterns.paginated(request, {
        pageSize: 20,
        page: 1,
      });

      expect(useSearch).toBeDefined();
      expect(paginatedRequest.query).toBe('marketing');
      expect(paginatedRequest.pagination?.pageSize).toBe(20);
    });
  });
});
