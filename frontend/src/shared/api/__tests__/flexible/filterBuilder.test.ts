/**
 * Filter Builder Tests
 *
 * Tests for complex filter building utilities with operator support.
 */

import { describe, it, expect } from 'vitest';
import {
  buildComplexFilters,
  FilterBuilder,
  createFilterBuilder,
  mergeFilters,
  toComplexFilters,
  isFilterOperator,
  isValidOperator,
  normalizeFilterValue,
} from '@/shared/api/filterBuilder';
import type { ComplexFilters, FilterOperator } from '@/shared/api/types';

describe('filterBuilder', () => {
  describe('isFilterOperator()', () => {
    it('should return true for valid filter operator object', () => {
      expect(isFilterOperator({ operator: 'gte', value: 1000 })).toBe(true);
    });

    it('should return false for plain string', () => {
      expect(isFilterOperator('active')).toBe(false);
    });

    it('should return false for number', () => {
      expect(isFilterOperator(123)).toBe(false);
    });

    it('should return false for object without operator', () => {
      expect(isFilterOperator({ foo: 'bar' })).toBe(false);
    });

    it('should return false for object without value', () => {
      expect(isFilterOperator({ operator: 'gte' })).toBe(false);
    });

    it('should return false for null', () => {
      expect(isFilterOperator(null)).toBe(false);
    });

    it('should return false for undefined', () => {
      expect(isFilterOperator(undefined)).toBe(false);
    });

    it('should return false for array', () => {
      expect(isFilterOperator(['a', 'b'])).toBe(false);
    });
  });

  describe('isValidOperator()', () => {
    const validOperators: FilterOperator[] = [
      'eq',
      'neq',
      'gt',
      'gte',
      'lt',
      'lte',
      'contains',
      'startsWith',
      'endsWith',
      'in',
      'nin',
    ];

    validOperators.forEach((op) => {
      it(`should return true for valid operator: ${op}`, () => {
        expect(isValidOperator(op)).toBe(true);
      });
    });

    it('should return false for invalid operator', () => {
      expect(isValidOperator('invalid')).toBe(false);
    });

    it('should return false for empty string', () => {
      expect(isValidOperator('')).toBe(false);
    });

    it('should be case-sensitive', () => {
      expect(isValidOperator('GTE')).toBe(false);
    });
  });

  describe('normalizeFilterValue()', () => {
    it('should normalize string value', () => {
      expect(normalizeFilterValue('active')).toBe('active');
    });

    it('should normalize number value', () => {
      expect(normalizeFilterValue(1000)).toBe('1000');
    });

    it('should normalize boolean true', () => {
      expect(normalizeFilterValue(true)).toBe('true');
    });

    it('should normalize boolean false', () => {
      expect(normalizeFilterValue(false)).toBe('false');
    });

    it('should normalize null to empty string', () => {
      expect(normalizeFilterValue(null)).toBe('');
    });

    it('should normalize array to comma-separated string', () => {
      expect(normalizeFilterValue(['a', 'b', 'c'])).toBe('a,b,c');
    });

    it('should normalize array with numbers', () => {
      expect(normalizeFilterValue([1, 2, 3])).toBe('1,2,3');
    });

    it('should normalize array with mixed types', () => {
      expect(normalizeFilterValue(['a', 1, true])).toBe('a,1,true');
    });

    it('should handle empty array', () => {
      expect(normalizeFilterValue([])).toBe('');
    });

    it('should normalize zero', () => {
      expect(normalizeFilterValue(0)).toBe('0');
    });
  });

  describe('buildComplexFilters()', () => {
    it('should build simple equality filter', () => {
      const filters: ComplexFilters = { status: 'active' };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[status]')).toBe('active');
    });

    it('should build operator-based filter', () => {
      const filters: ComplexFilters = {
        size_bytes: { operator: 'gte', value: 1000000 },
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[size_bytes][gte]')).toBe('1000000');
    });

    it('should build multiple filters', () => {
      const filters: ComplexFilters = {
        status: 'active',
        type: 'video',
        size_bytes: { operator: 'gte', value: 1000 },
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[status]')).toBe('active');
      expect(params.get('filter[type]')).toBe('video');
      expect(params.get('filter[size_bytes][gte]')).toBe('1000');
    });

    it('should build in operator filter', () => {
      const filters: ComplexFilters = {
        tags: { operator: 'in', value: 'marketing,sales' },
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[tags][in]')).toBe('marketing,sales');
    });

    it('should build array filter as implicit in', () => {
      const filters: ComplexFilters = {
        tags: ['marketing', 'sales'],
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[tags]')).toBe('marketing,sales');
    });

    it('should build contains operator filter', () => {
      const filters: ComplexFilters = {
        name: { operator: 'contains', value: 'video' },
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[name][contains]')).toBe('video');
    });

    it('should build startsWith operator filter', () => {
      const filters: ComplexFilters = {
        name: { operator: 'startsWith', value: 'test' },
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[name][startsWith]')).toBe('test');
    });

    it('should build endsWith operator filter', () => {
      const filters: ComplexFilters = {
        name: { operator: 'endsWith', value: '.mp4' },
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[name][endsWith]')).toBe('.mp4');
    });

    it('should skip null values', () => {
      const filters: ComplexFilters = {
        status: 'active',
        type: null,
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[status]')).toBe('active');
      expect(params.has('filter[type]')).toBe(false);
    });

    it('should skip undefined values', () => {
      const filters: ComplexFilters = {
        status: 'active',
        type: undefined as unknown as string,
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[status]')).toBe('active');
      expect(params.has('filter[type]')).toBe(false);
    });

    it('should skip empty string values', () => {
      const filters: ComplexFilters = {
        status: 'active',
        type: '',
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[status]')).toBe('active');
      expect(params.has('filter[type]')).toBe(false);
    });

    it('should throw on invalid operator', () => {
      const filters: ComplexFilters = {
        field: { operator: 'invalid' as FilterOperator, value: 'test' },
      };

      expect(() => buildComplexFilters(filters)).toThrow('Invalid filter operator: invalid');
    });

    it('should handle boolean values', () => {
      const filters: ComplexFilters = {
        active: true,
        archived: false,
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[active]')).toBe('true');
      expect(params.get('filter[archived]')).toBe('false');
    });

    it('should handle number values', () => {
      const filters: ComplexFilters = {
        count: 42,
        score: 0,
      };
      const params = buildComplexFilters(filters);

      expect(params.get('filter[count]')).toBe('42');
      expect(params.get('filter[score]')).toBe('0');
    });

    it('should handle empty filters object', () => {
      const params = buildComplexFilters({});

      expect(params.toString()).toBe('');
    });

    it('should skip operator values with null', () => {
      const filters: ComplexFilters = {
        field: { operator: 'gte', value: null },
      };
      const params = buildComplexFilters(filters);

      expect(params.has('filter[field][gte]')).toBe(false);
    });
  });

  describe('FilterBuilder class', () => {
    describe('where()', () => {
      it('should add equality filter', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active');

        const params = builder.build();
        expect(params.get('filter[status]')).toBe('active');
      });

      it('should chain multiple where calls', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active').where('type', 'video');

        const params = builder.build();
        expect(params.get('filter[status]')).toBe('active');
        expect(params.get('filter[type]')).toBe('video');
      });

      it('should handle numeric values', () => {
        const builder = new FilterBuilder();
        builder.where('count', 42);

        const params = builder.build();
        expect(params.get('filter[count]')).toBe('42');
      });

      it('should handle boolean values', () => {
        const builder = new FilterBuilder();
        builder.where('active', true);

        const params = builder.build();
        expect(params.get('filter[active]')).toBe('true');
      });
    });

    describe('compare()', () => {
      it('should add comparison filter', () => {
        const builder = new FilterBuilder();
        builder.compare('size_bytes', 'gte', 1000);

        const params = builder.build();
        expect(params.get('filter[size_bytes][gte]')).toBe('1000');
      });

      it('should support all comparison operators', () => {
        const builder = new FilterBuilder();
        builder
          .compare('f1', 'gt', 100)
          .compare('f2', 'gte', 100)
          .compare('f3', 'lt', 100)
          .compare('f4', 'lte', 100)
          .compare('f5', 'eq', 100)
          .compare('f6', 'neq', 100);

        const params = builder.build();
        expect(params.get('filter[f1][gt]')).toBe('100');
        expect(params.get('filter[f2][gte]')).toBe('100');
        expect(params.get('filter[f3][lt]')).toBe('100');
        expect(params.get('filter[f4][lte]')).toBe('100');
        expect(params.get('filter[f5][eq]')).toBe('100');
        expect(params.get('filter[f6][neq]')).toBe('100');
      });

      it('should throw on invalid operator', () => {
        const builder = new FilterBuilder();

        expect(() => builder.compare('field', 'invalid' as FilterOperator, 100)).toThrow(
          'Invalid filter operator: invalid'
        );
      });

      it('should handle null value', () => {
        const builder = new FilterBuilder();
        builder.compare('field', 'eq', null);

        const params = builder.build();
        expect(params.has('filter[field][eq]')).toBe(false);
      });
    });

    describe('range()', () => {
      it('should add range filter with min and max', () => {
        const builder = new FilterBuilder();
        builder.range('duration', 0, 300);

        const params = builder.build();
        expect(params.get('filter[duration__gte][gte]')).toBe('0');
        expect(params.get('filter[duration__lte][lte]')).toBe('300');
      });

      it('should chain with other filters', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active').range('size', 1000, 5000);

        const params = builder.build();
        expect(params.get('filter[status]')).toBe('active');
        expect(params.get('filter[size__gte][gte]')).toBe('1000');
        expect(params.get('filter[size__lte][lte]')).toBe('5000');
      });
    });

    describe('in()', () => {
      it('should add in filter', () => {
        const builder = new FilterBuilder();
        builder.in('tags', ['marketing', 'sales']);

        const params = builder.build();
        expect(params.get('filter[tags][in]')).toBe('marketing,sales');
      });

      it('should handle numeric array', () => {
        const builder = new FilterBuilder();
        builder.in('ids', [1, 2, 3]);

        const params = builder.build();
        expect(params.get('filter[ids][in]')).toBe('1,2,3');
      });

      it('should handle boolean array', () => {
        const builder = new FilterBuilder();
        builder.in('flags', [true, false]);

        const params = builder.build();
        expect(params.get('filter[flags][in]')).toBe('true,false');
      });

      it('should skip empty array', () => {
        const builder = new FilterBuilder();
        builder.in('tags', []);

        const params = builder.build();
        expect(params.has('filter[tags][in]')).toBe(false);
      });
    });

    describe('notIn()', () => {
      it('should add not in filter', () => {
        const builder = new FilterBuilder();
        builder.notIn('tags', ['spam', 'deleted']);

        const params = builder.build();
        expect(params.get('filter[tags][nin]')).toBe('spam,deleted');
      });

      it('should skip empty array', () => {
        const builder = new FilterBuilder();
        builder.notIn('tags', []);

        const params = builder.build();
        expect(params.has('filter[tags][nin]')).toBe(false);
      });
    });

    describe('search()', () => {
      it('should add contains search filter by default', () => {
        const builder = new FilterBuilder();
        builder.search('name', 'video');

        const params = builder.build();
        expect(params.get('filter[name][contains]')).toBe('video');
      });

      it('should add startsWith search filter', () => {
        const builder = new FilterBuilder();
        builder.search('name', 'test', 'startsWith');

        const params = builder.build();
        expect(params.get('filter[name][startsWith]')).toBe('test');
      });

      it('should add endsWith search filter', () => {
        const builder = new FilterBuilder();
        builder.search('name', '.mp4', 'endsWith');

        const params = builder.build();
        expect(params.get('filter[name][endsWith]')).toBe('.mp4');
      });

      it('should skip empty text', () => {
        const builder = new FilterBuilder();
        builder.search('name', '');

        const params = builder.build();
        expect(params.has('filter[name][contains]')).toBe(false);
      });
    });

    describe('toObject()', () => {
      it('should return internal filters object', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active').compare('size', 'gte', 1000);

        const obj = builder.toObject();
        expect(obj).toEqual({
          status: 'active',
          size: { operator: 'gte', value: 1000 },
        });
      });

      it('should return copy, not reference', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active');

        const obj1 = builder.toObject();
        obj1.extra = 'modified';

        const obj2 = builder.toObject();
        expect(obj2).not.toHaveProperty('extra');
      });
    });

    describe('clear()', () => {
      it('should clear all filters', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active').where('type', 'video');

        builder.clear();

        const params = builder.build();
        expect(params.toString()).toBe('');
      });

      it('should return builder for chaining', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active').clear().where('type', 'video');

        const params = builder.build();
        expect(params.get('filter[status]')).toBeNull();
        expect(params.get('filter[type]')).toBe('video');
      });
    });

    describe('isEmpty()', () => {
      it('should return true for empty builder', () => {
        const builder = new FilterBuilder();
        expect(builder.isEmpty()).toBe(true);
      });

      it('should return false after adding filter', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active');
        expect(builder.isEmpty()).toBe(false);
      });

      it('should return true after clearing', () => {
        const builder = new FilterBuilder();
        builder.where('status', 'active').clear();
        expect(builder.isEmpty()).toBe(true);
      });
    });

    describe('Integration: Complex filter building', () => {
      it('should build complex multi-filter query', () => {
        const builder = new FilterBuilder();
        builder
          .where('status', 'active')
          .compare('size_bytes', 'gte', 1000000)
          .in('tags', ['marketing', 'sales'])
          .search('name', 'video', 'contains')
          .range('duration', 0, 300);

        const params = builder.build();
        expect(params.get('filter[status]')).toBe('active');
        expect(params.get('filter[size_bytes][gte]')).toBe('1000000');
        expect(params.get('filter[tags][in]')).toBe('marketing,sales');
        expect(params.get('filter[name][contains]')).toBe('video');
        expect(params.get('filter[duration__gte][gte]')).toBe('0');
        expect(params.get('filter[duration__lte][lte]')).toBe('300');
      });
    });
  });

  describe('createFilterBuilder()', () => {
    it('should create a new FilterBuilder instance', () => {
      const builder = createFilterBuilder();
      expect(builder).toBeInstanceOf(FilterBuilder);
    });

    it('should create typed builder', () => {
      interface AssetFilters {
        status: string;
        size_bytes: number;
        tags: string[];
      }

      const builder = createFilterBuilder<AssetFilters>();
      builder.where('status', 'active');

      const params = builder.build();
      expect(params.get('filter[status]')).toBe('active');
    });
  });

  describe('mergeFilters()', () => {
    it('should merge multiple filter objects', () => {
      const filters1: ComplexFilters = { status: 'active' };
      const filters2: ComplexFilters = { type: 'video' };

      const merged = mergeFilters(filters1, filters2);

      expect(merged).toEqual({ status: 'active', type: 'video' });
    });

    it('should override earlier values with later ones', () => {
      const filters1: ComplexFilters = { status: 'active' };
      const filters2: ComplexFilters = { status: 'archived' };

      const merged = mergeFilters(filters1, filters2);

      expect(merged).toEqual({ status: 'archived' });
    });

    it('should handle empty objects', () => {
      const merged = mergeFilters({}, {});
      expect(merged).toEqual({});
    });

    it('should merge three or more objects', () => {
      const f1: ComplexFilters = { a: '1' };
      const f2: ComplexFilters = { b: '2' };
      const f3: ComplexFilters = { c: '3' };

      const merged = mergeFilters(f1, f2, f3);

      expect(merged).toEqual({ a: '1', b: '2', c: '3' });
    });

    it('should merge complex operator filters', () => {
      const filters1: ComplexFilters = { size: { operator: 'gte', value: 1000 } };
      const filters2: ComplexFilters = { count: { operator: 'lt', value: 100 } };

      const merged = mergeFilters(filters1, filters2);

      expect(merged).toEqual({
        size: { operator: 'gte', value: 1000 },
        count: { operator: 'lt', value: 100 },
      });
    });
  });

  describe('toComplexFilters()', () => {
    it('should convert simple filters to complex format', () => {
      const simple = { status: 'active', limit: 10 };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({ status: 'active', limit: 10 });
    });

    it('should skip undefined values', () => {
      const simple = { status: 'active', type: undefined };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({ status: 'active' });
    });

    it('should skip null values', () => {
      const simple = { status: 'active', type: null };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({ status: 'active' });
    });

    it('should preserve array values', () => {
      const simple = { tags: ['a', 'b'] };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({ tags: ['a', 'b'] });
    });

    it('should preserve operator objects', () => {
      const simple = {
        status: 'active',
        size: { operator: 'gte', value: 1000 },
      };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({
        status: 'active',
        size: { operator: 'gte', value: 1000 },
      });
    });

    it('should handle boolean values', () => {
      const simple = { active: true, archived: false };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({ active: true, archived: false });
    });

    it('should handle number values', () => {
      const simple = { count: 42, score: 0 };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({ count: 42, score: 0 });
    });

    it('should skip non-primitive values except arrays and operators', () => {
      const simple = {
        status: 'active',
        meta: { nested: 'object' }, // Should be skipped
        tags: ['a', 'b'], // Should be included
        size: { operator: 'gte', value: 1000 }, // Should be included
      };
      const complex = toComplexFilters(simple);

      expect(complex).toEqual({
        status: 'active',
        tags: ['a', 'b'],
        size: { operator: 'gte', value: 1000 },
      });
    });
  });
});
