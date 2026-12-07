/**
 * The entities grid's sort selection as the server's `sort` parameter.
 *
 * The list is ordered by `GET /entities` itself (the search projection sorts before it
 * pages), so the order is right on every page, not only once every page has loaded. This
 * module only translates the store's selection to the wire token and back.
 */

import {
  DEFAULT_VISIBLE_LIFECYCLE_STATES,
  type EntityFieldSort,
  type EntitySort,
  type EntitySortField,
  type IdentityLifecycleState,
} from '../types';

const FIELD_PREFIX = 'field:';

/** Whether a sort key is a metadata field of the selected type. */
export function isFieldSort(field: EntitySortField): field is EntityFieldSort {
  return field.startsWith(FIELD_PREFIX);
}

/** The metadata field a field sort names (`field:country` → `country`). */
export function fieldSortName(field: EntityFieldSort): string {
  return field.slice(FIELD_PREFIX.length);
}

/** The sort key for one metadata field. */
export function fieldSortKey(name: string): EntityFieldSort {
  return `${FIELD_PREFIX}${name}`;
}

/**
 * The `sort` query parameter: `name`, `createdAt`, `updatedAt` or `field.<name>`, with a
 * leading `-` for descending.
 */
export function entitySortParam(sort: EntitySort): string {
  const key = isFieldSort(sort.field) ? `field.${fieldSortName(sort.field)}` : sort.field;
  return sort.direction === 'desc' ? `-${key}` : key;
}

/**
 * The `lifecycleState` parameter for a lifecycle selection, shared by the list and the
 * facet reads so their counts agree. `undefined` for the default selection (the server
 * applies the same default), `all` for none, else the states comma-joined.
 */
export function lifecycleStateParam(states: readonly IdentityLifecycleState[]): string | undefined {
  const selected = [...states].sort();
  const isDefault =
    selected.length === DEFAULT_VISIBLE_LIFECYCLE_STATES.length &&
    selected.every((state) => DEFAULT_VISIBLE_LIFECYCLE_STATES.includes(state));
  if (isDefault) return undefined;
  return selected.length === 0 ? 'all' : selected.join(',');
}
