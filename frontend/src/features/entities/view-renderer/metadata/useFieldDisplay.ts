/**
 * Which fields a metadata table shows, and in what order: the block's display settings.
 *
 * The list comes from the entity type's presentation when the namespace is the type's own
 * (the entity type read already carries it), else from the block that claims the
 * namespace. The version's field names, which say which keys are named and which are
 * unnamed, come from the block's live version. While any of that is unread the order is
 * empty and the table shows every row and hides none, so a card never flashes or reshuffles.
 *
 * `.ts`, not `.tsx`: no component here, and a `.tsx` of non-components would spend the
 * react-refresh warning budget.
 */

import { useMemo } from 'react';
import {
  useNamespaceCatalog,
  useNamespaceFieldNames,
} from '@/features/asset-detail/api/namespace-catalog';
import {
  displayOrder,
  showOfFrom,
  type FieldDisplayEntry,
  type FieldShow,
  type UnnamedKeys,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';
import { useEntityTypes } from '../../api';
import type { Entity } from '../../types';

const NO_DISPLAY: readonly FieldDisplayEntry[] = [];

export interface FieldDisplay {
  /** The order to draw named fields in; empty while the block is unknown. */
  order: string[];
  /** A field's state; `card` for a name the block does not list. */
  showOf: (name: string) => FieldShow;
  /** What to do with a key the block does not name. */
  unnamedKeys: UnnamedKeys;
}

/**
 * The entity type's own display list, as its type read carries it. For an uncurated field
 * group, which draws the entity's own values and has no namespace to read a block for. Costs
 * no read: the entity page already loads the type catalog.
 */
export function useTypeFieldDisplay(entity: Entity | undefined): {
  fieldDisplay: readonly FieldDisplayEntry[];
} {
  const { data: types } = useEntityTypes();
  const fieldDisplay =
    types?.find((candidate) => candidate.id === entity?.entityTypeId)?.presentation?.fieldDisplay ??
    NO_DISPLAY;
  return useMemo(() => ({ fieldDisplay }), [fieldDisplay]);
}

export function useFieldDisplay(
  entity: Entity | undefined,
  namespace: string | null
): FieldDisplay {
  const { data: types } = useEntityTypes();
  const { byNamespace } = useNamespaceCatalog();
  const entry = namespace === null ? undefined : byNamespace.get(namespace);
  const { versionNames } = useNamespaceFieldNames(entry);
  const type = types?.find((candidate) => candidate.id === entity?.entityTypeId);
  // The type owns the namespace when its schema is that namespace, or the block behind it, or
  // the namespace is the type's own (`entity.{type}`). The entity type read already carries
  // the settings then, so a reader with no `schemas:read` still gets them.
  const ownsNamespace =
    namespace !== null &&
    type !== undefined &&
    (type.sourceSchemaId === namespace ||
      (entry?.blockId !== undefined && entry.blockId === type.sourceSchemaId) ||
      namespace === `entity.${type.id}`);
  const presentation = ownsNamespace ? type.presentation : null;
  const fieldDisplay = presentation
    ? (presentation.fieldDisplay ?? NO_DISPLAY)
    : (entry?.fieldDisplay ?? NO_DISPLAY);
  const unnamedKeys: UnnamedKeys = presentation
    ? (presentation.unnamedKeys ?? 'more')
    : (entry?.unnamedKeys ?? 'more');

  return useMemo(
    () => ({
      order: displayOrder(versionNames, fieldDisplay),
      showOf: showOfFrom(fieldDisplay),
      unnamedKeys,
    }),
    [versionNames, fieldDisplay, unnamedKeys]
  );
}
