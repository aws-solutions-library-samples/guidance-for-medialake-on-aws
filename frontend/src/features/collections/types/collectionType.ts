/** Collection type wire types (`collection-types`). */

import type { ItemKind } from './items';

/** A type binds a block by namespace; writes are checked against its newest live major. */
export interface TypeBlockRef {
  namespace: string;
}

export type ActionSlot = 'toolbar' | 'itemMenu' | 'bulkBar';

/** Start a pipeline with the whole collection, or with the selected items, as input. */
export interface PipelineActionTarget {
  kind: 'pipeline';
  pipelineId: string;
  input: 'collection' | 'items';
}

/** Open an in-app route (an absolute path with a single leading slash). */
export interface LinkActionTarget {
  kind: 'link';
  route: string;
}

export type ActionTarget = PipelineActionTarget | LinkActionTarget;

/** Alias kept for the types admin editor. */
export type TypeActionTarget = ActionTarget;

/** One button in an action slot. A label key (i18n) or a plain label is required. */
export interface TypeAction {
  /** Lowercase slug, unique across all slots of the type. */
  id: string;
  /** An i18n key; `label` is the plain-text fallback. At least one is set. */
  labelKey?: string;
  label?: string;
  icon?: string;
  /** Permission the caller needs, for example `collections:read`. */
  requires: string;
  target: ActionTarget;
}

export const ACTION_SLOTS = ['toolbar', 'itemMenu', 'bulkBar'] as const;
/** The API refuses more than this many actions in one slot. */
export const MAX_ACTIONS_PER_SLOT = 10;

export type TypeActions = Record<ActionSlot, TypeAction[]>;

export interface CollectionType {
  typeId: string;
  name: string;
  description: string;
  icon?: string;
  color?: string;
  allowedItemKinds: ItemKind[];
  allowedMediaTypes: string[];
  noDuplicateAssets: boolean;
  versioned: boolean;
  block?: TypeBlockRef;
  actions: TypeActions;
  isSystem: boolean;
  version: number;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
}

export interface CreateCollectionTypeInput {
  typeId: string;
  name: string;
  description?: string;
  icon?: string;
  color?: string;
  allowedItemKinds?: ItemKind[];
  allowedMediaTypes?: string[];
  noDuplicateAssets?: boolean;
  versioned?: boolean;
  block?: TypeBlockRef;
  actions?: Partial<TypeActions>;
}

export interface UpdateCollectionTypeInput extends Partial<
  Omit<CreateCollectionTypeInput, 'typeId'>
> {
  expectedVersion: number;
}

export interface DeletedCollectionType {
  typeId: string;
  deleted: true;
}

/** `GET collection-types/{typeId}/schema`: the compiled JSON Schema of the type's block. */
export interface CollectionTypeSchema {
  typeId: string;
  /** Absent, with `schema: null`, for a type that has no block. */
  namespace?: string;
  /** The newest live major the schema was compiled from. */
  major?: number;
  contentHash?: string;
  schema: Record<string, unknown> | null;
}
