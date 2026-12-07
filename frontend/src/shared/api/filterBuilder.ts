/**
 * Complex Filter Builder
 *
 * Utilities for building complex filters with operator support.
 * Generates query parameters with nested syntax: filter[field][operator]=value
 */

import type {
  ComplexFilters,
  FilterOperator,
  FilterOperatorValue,
  FilterValueArray,
} from './types';

// Type Guards

/**
 * Check if a value is a filter operator object
 *
 * @param value - Value to check
 * @returns True if value is a FilterOperatorValue
 *
 * @example
 * ```ts
 * isFilterOperator({ operator: "gte", value: 1000 }); // true
 * isFilterOperator("active"); // false
 * isFilterOperator({ foo: "bar" }); // false
 * ```
 */
export function isFilterOperator(value: unknown): value is FilterOperatorValue {
  return (
    typeof value === 'object' &&
    value !== null &&
    'operator' in value &&
    'value' in value &&
    typeof (value as FilterOperatorValue).operator === 'string'
  );
}

/**
 * Check if a value is a valid filter operator string
 *
 * @param operator - Operator to check
 * @returns True if operator is valid
 */
export function isValidOperator(operator: string): operator is FilterOperator {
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
  return validOperators.includes(operator as FilterOperator);
}

// Value Normalization

/**
 * Normalize a filter value to a string representation
 *
 * Converts various value types to their string representation for URL encoding.
 * Arrays are joined with commas.
 *
 * @param value - Value to normalize
 * @returns String representation of the value
 *
 * @example
 * ```ts
 * normalizeFilterValue("active"); // "active"
 * normalizeFilterValue(1000); // "1000"
 * normalizeFilterValue(true); // "true"
 * normalizeFilterValue(null); // ""
 * normalizeFilterValue(["a", "b"]); // "a,b"
 * ```
 */
export function normalizeFilterValue(
  value: string | number | boolean | null | FilterValueArray
): string {
  if (value === null) {
    return '';
  }

  if (Array.isArray(value)) {
    return value.map((v) => String(v)).join(',');
  }

  if (typeof value === 'boolean') {
    return value ? 'true' : 'false';
  }

  return String(value);
}

// Complex Filter Building

/**
 * Build URLSearchParams from complex filters with operator support
 *
 * Converts a complex filters object into URL search parameters.
 * Supports nested operator syntax: filter[field][operator]=value
 *
 * @param filters - Complex filters object
 * @returns URLSearchParams with encoded filters
 *
 * @example
 * ```ts
 * const filters = {
 *   status: "active",
 *   size_bytes: { operator: "gte", value: 1000000 },
 *   tags: { operator: "in", value: ["marketing", "sales"] },
 *   name: { operator: "contains", value: "video" }
 * };
 *
 * const params = buildComplexFilters(filters);
 * // Generates:
 * // filter[status]=active
 * // filter[size_bytes][gte]=1000000
 * // filter[tags][in]=marketing,sales
 * // filter[name][contains]=video
 * ```
 */
export function buildComplexFilters(filters: ComplexFilters): URLSearchParams {
  const params = new URLSearchParams();

  for (const [field, value] of Object.entries(filters)) {
    // Skip null, undefined, and empty string values
    if (value === undefined || value === null || value === '') {
      continue;
    }

    if (isFilterOperator(value)) {
      // Operator-based filter: filter[field][operator]=value
      const operator = value.operator;
      const filterValue = value.value;

      if (!isValidOperator(operator)) {
        throw new Error(`Invalid filter operator: ${operator}`);
      }

      const key = `filter[${field}][${operator}]`;
      const normalizedValue = normalizeFilterValue(filterValue);

      if (normalizedValue !== '') {
        params.set(key, normalizedValue);
      }
    } else if (Array.isArray(value)) {
      // Array value (implicit 'in' operator): filter[field]=value1,value2
      const key = `filter[${field}]`;
      const normalizedValue = normalizeFilterValue(value);

      if (normalizedValue !== '') {
        params.set(key, normalizedValue);
      }
    } else {
      // Simple equality filter: filter[field]=value
      const key = `filter[${field}]`;
      const normalizedValue = normalizeFilterValue(value);

      if (normalizedValue !== '') {
        params.set(key, normalizedValue);
      }
    }
  }

  return params;
}

// Filter Builder Class

/**
 * Fluent filter builder for constructing complex queries
 *
 * Provides a chainable API for building filters with various operators.
 *
 * @example
 * ```ts
 * const filters = new FilterBuilder()
 *   .where("status", "active")
 *   .compare("size_bytes", "gte", 1000000)
 *   .in("tags", ["marketing", "sales"])
 *   .search("name", "video", "contains")
 *   .range("duration", 0, 300)
 *   .build();
 * ```
 */
export class FilterBuilder<TFilters = Record<string, unknown>> {
  private filters: ComplexFilters = {};

  /**
   * Set an equality filter
   *
   * @param field - Field name
   * @param value - Value to match
   * @returns This builder for chaining
   */
  where(field: keyof TFilters, value: string | number | boolean): this {
    this.filters[field as string] = value;
    return this;
  }

  /**
   * Set a comparison filter
   *
   * @param field - Field name
   * @param operator - Comparison operator
   * @param value - Value to compare against
   * @returns This builder for chaining
   */
  compare(
    field: keyof TFilters,
    operator: FilterOperator,
    value: string | number | boolean | null
  ): this {
    if (!isValidOperator(operator)) {
      throw new Error(`Invalid filter operator: ${operator}`);
    }
    this.filters[field as string] = { operator, value };
    return this;
  }

  /**
   * Set a range filter (between two values)
   *
   * @param field - Field name
   * @param min - Minimum value (inclusive)
   * @param max - Maximum value (inclusive)
   * @returns This builder for chaining
   */
  range(field: keyof TFilters, min: number, max: number): this {
    // Add both gte and lte filters
    this.filters[`${String(field)}__gte`] = { operator: 'gte', value: min };
    this.filters[`${String(field)}__lte`] = { operator: 'lte', value: max };
    return this;
  }

  /**
   * Set an 'in' array filter
   *
   * @param field - Field name
   * @param values - Array of values to match
   * @returns This builder for chaining
   */
  in(field: keyof TFilters, values: Array<string | number | boolean>): this {
    if (values.length === 0) {
      return this;
    }
    this.filters[field as string] = { operator: 'in', value: values.join(',') };
    return this;
  }

  /**
   * Set a 'not in' array filter
   *
   * @param field - Field name
   * @param values - Array of values to exclude
   * @returns This builder for chaining
   */
  notIn(field: keyof TFilters, values: Array<string | number | boolean>): this {
    if (values.length === 0) {
      return this;
    }
    this.filters[field as string] = { operator: 'nin', value: values.join(',') };
    return this;
  }

  /**
   * Set a text search filter
   *
   * @param field - Field name
   * @param text - Text to search for
   * @param operator - Search operator (default: "contains")
   * @returns This builder for chaining
   */
  search(
    field: keyof TFilters,
    text: string,
    operator: 'contains' | 'startsWith' | 'endsWith' = 'contains'
  ): this {
    if (!text) {
      return this;
    }
    this.filters[field as string] = { operator, value: text };
    return this;
  }

  /**
   * Build URLSearchParams from the filters
   *
   * @returns URLSearchParams with encoded filters
   */
  build(): URLSearchParams {
    return buildComplexFilters(this.filters);
  }

  /**
   * Get raw filter object
   *
   * @returns The internal filters object
   */
  toObject(): ComplexFilters {
    return { ...this.filters };
  }

  /**
   * Clear all filters
   *
   * @returns This builder for chaining
   */
  clear(): this {
    this.filters = {};
    return this;
  }

  /**
   * Check if any filters are set
   *
   * @returns True if filters are set, false otherwise
   */
  isEmpty(): boolean {
    return Object.keys(this.filters).length === 0;
  }
}

// Factory Function

/**
 * Create a new filter builder instance
 *
 * Convenience factory function for creating a typed filter builder.
 *
 * @returns New FilterBuilder instance
 *
 * @example
 * ```ts
 * interface AssetFilters {
 *   status: string;
 *   size_bytes: number;
 *   tags: string[];
 * }
 *
 * const builder = createFilterBuilder<AssetFilters>();
 * const params = builder
 *   .where("status", "active")
 *   .compare("size_bytes", "gte", 1000000)
 *   .build();
 * ```
 */
export function createFilterBuilder<TFilters = Record<string, unknown>>(): FilterBuilder<TFilters> {
  return new FilterBuilder<TFilters>();
}

// Helper Functions

/**
 * Merge multiple filter objects into one
 *
 * Later filters override earlier ones for the same field.
 *
 * @param filters - Array of filter objects to merge
 * @returns Merged filter object
 *
 * @example
 * ```ts
 * const merged = mergeFilters(
 *   { status: "active" },
 *   { size_bytes: { operator: "gte", value: 1000 } }
 * );
 * // Returns: { status: "active", size_bytes: { operator: "gte", value: 1000 } }
 * ```
 */
export function mergeFilters(...filters: ComplexFilters[]): ComplexFilters {
  return Object.assign({}, ...filters);
}

/**
 * Convert simple filters to complex filters format
 *
 * Useful for migrating from simple key-value filters to complex format.
 *
 * @param filters - Simple filter object
 * @returns Complex filters object
 *
 * @example
 * ```ts
 * const complex = toComplexFilters({ status: "active", limit: 10 });
 * // Returns: { status: "active", limit: 10 }
 * ```
 */
export function toComplexFilters(filters: Record<string, unknown>): ComplexFilters {
  const complex: ComplexFilters = {};

  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null) {
      continue;
    }

    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      complex[key] = value;
    } else if (Array.isArray(value)) {
      complex[key] = value as FilterValueArray;
    } else if (isFilterOperator(value)) {
      complex[key] = value;
    }
  }

  return complex;
}
