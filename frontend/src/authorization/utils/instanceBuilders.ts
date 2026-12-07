/**
 * Instance Builder Helpers
 *
 * Create CASL-compatible subject instances with `__typename` from API response data.
 * Each builder attaches the correct type discriminator for CASL's `detectSubjectType()`
 * and casts string fields to their typed equivalents.
 */

import type { AssetInstance, CollectionInstance, WorkflowInstance, UserInstance } from '../types';
import type {
  AssetStatusType,
  CollectionVisibilityType,
  Role,
  WorkflowStatusType,
} from '../constants';

/**
 * Creates a CASL-compatible Asset instance from API response data.
 *
 * @param asset - Object with asset permission-relevant fields
 * @returns AssetInstance with `__typename: 'Asset'`
 */
export function toAssetInstance(asset: {
  id: string;
  tenantId: string;
  ownerId: string;
  status: string;
  isPublished?: boolean;
}): AssetInstance {
  return {
    __typename: 'Asset',
    id: asset.id,
    tenantId: asset.tenantId,
    ownerId: asset.ownerId,
    status: asset.status as AssetStatusType,
    isPublished: asset.isPublished,
  };
}

/**
 * Creates a CASL-compatible Collection instance from API response data.
 *
 * @param collection - Object with collection permission-relevant fields
 * @returns CollectionInstance with `__typename: 'Collection'`
 */
export function toCollectionInstance(collection: {
  id: string;
  tenantId: string;
  ownerId: string;
  visibility: string;
  memberIds?: string[];
}): CollectionInstance {
  return {
    __typename: 'Collection',
    id: collection.id,
    tenantId: collection.tenantId,
    ownerId: collection.ownerId,
    visibility: collection.visibility as CollectionVisibilityType,
    memberIds: collection.memberIds,
  };
}

/**
 * Creates a CASL-compatible Workflow instance from API response data.
 *
 * @param workflow - Object with workflow permission-relevant fields
 * @returns WorkflowInstance with `__typename: 'Workflow'`
 */
export function toWorkflowInstance(workflow: {
  id: string;
  tenantId: string;
  ownerId: string;
  status: string;
  isTemplate?: boolean;
}): WorkflowInstance {
  return {
    __typename: 'Workflow',
    id: workflow.id,
    tenantId: workflow.tenantId,
    ownerId: workflow.ownerId,
    status: workflow.status as WorkflowStatusType,
    isTemplate: workflow.isTemplate,
  };
}

/**
 * Creates a CASL-compatible User instance from API response data.
 *
 * @param user - Object with user permission-relevant fields
 * @returns UserInstance with `__typename: 'User'`
 */
export function toUserInstance(user: {
  id: string;
  tenantId: string;
  userId: string;
  roles: string[];
}): UserInstance {
  return {
    __typename: 'User',
    id: user.id,
    tenantId: user.tenantId,
    userId: user.userId,
    roles: user.roles as Role[],
  };
}
