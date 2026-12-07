/**
 * Unit tests for instance builder helpers.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  toAssetInstance,
  toCollectionInstance,
  toWorkflowInstance,
  toUserInstance,
} from '../utils/instanceBuilders';

describe('toAssetInstance', () => {
  it('attaches __typename "Asset" and preserves all fields', () => {
    const input = {
      id: 'a-1',
      tenantId: 'tenant-1',
      ownerId: 'user-1',
      status: 'ready',
      isPublished: true,
    };

    const result = toAssetInstance(input);

    expect(result.__typename).toBe('Asset');
    expect(result.id).toBe('a-1');
    expect(result.tenantId).toBe('tenant-1');
    expect(result.ownerId).toBe('user-1');
    expect(result.status).toBe('ready');
    expect(result.isPublished).toBe(true);
  });

  it('handles optional isPublished as undefined', () => {
    const input = {
      id: 'a-2',
      tenantId: 'tenant-1',
      ownerId: 'user-1',
      status: 'draft',
    };

    const result = toAssetInstance(input);

    expect(result.__typename).toBe('Asset');
    expect(result.isPublished).toBeUndefined();
  });
});

describe('toCollectionInstance', () => {
  it('attaches __typename "Collection" and preserves all fields', () => {
    const input = {
      id: 'c-1',
      tenantId: 'tenant-1',
      ownerId: 'user-1',
      visibility: 'shared',
      memberIds: ['user-2', 'user-3'],
    };

    const result = toCollectionInstance(input);

    expect(result.__typename).toBe('Collection');
    expect(result.id).toBe('c-1');
    expect(result.tenantId).toBe('tenant-1');
    expect(result.ownerId).toBe('user-1');
    expect(result.visibility).toBe('shared');
    expect(result.memberIds).toEqual(['user-2', 'user-3']);
  });

  it('handles optional memberIds as undefined', () => {
    const input = {
      id: 'c-2',
      tenantId: 'tenant-1',
      ownerId: 'user-1',
      visibility: 'private',
    };

    const result = toCollectionInstance(input);

    expect(result.__typename).toBe('Collection');
    expect(result.memberIds).toBeUndefined();
  });
});

describe('toWorkflowInstance', () => {
  it('attaches __typename "Workflow" and preserves all fields', () => {
    const input = {
      id: 'w-1',
      tenantId: 'tenant-1',
      ownerId: 'user-1',
      status: 'active',
      isTemplate: true,
    };

    const result = toWorkflowInstance(input);

    expect(result.__typename).toBe('Workflow');
    expect(result.id).toBe('w-1');
    expect(result.tenantId).toBe('tenant-1');
    expect(result.ownerId).toBe('user-1');
    expect(result.status).toBe('active');
    expect(result.isTemplate).toBe(true);
  });

  it('handles optional isTemplate as undefined', () => {
    const input = {
      id: 'w-2',
      tenantId: 'tenant-1',
      ownerId: 'user-1',
      status: 'draft',
    };

    const result = toWorkflowInstance(input);

    expect(result.__typename).toBe('Workflow');
    expect(result.isTemplate).toBeUndefined();
  });
});

describe('toUserInstance', () => {
  it('attaches __typename "User" and preserves all fields', () => {
    const input = {
      id: 'u-1',
      tenantId: 'tenant-1',
      userId: 'u-1',
      roles: ['admin', 'editor'],
    };

    const result = toUserInstance(input);

    expect(result.__typename).toBe('User');
    expect(result.id).toBe('u-1');
    expect(result.tenantId).toBe('tenant-1');
    expect(result.userId).toBe('u-1');
    expect(result.roles).toEqual(['admin', 'editor']);
  });
});

/**
 * Instance builder type tag and field preservation
 *
 * For any input object passed to each builder, the returned instance shall have
 * __typename set to the correct Subject constant, and all input fields shall be preserved.
 */
describe('Instance builder type tag and field preservation', () => {
  const assetInputArb = fc.record({
    id: fc.string({ minLength: 1 }),
    tenantId: fc.string({ minLength: 1 }),
    ownerId: fc.string({ minLength: 1 }),
    status: fc.constantFrom('draft', 'processing', 'ready', 'published', 'archived', 'error'),
    isPublished: fc.option(fc.boolean(), { nil: undefined }),
  });

  const collectionInputArb = fc.record({
    id: fc.string({ minLength: 1 }),
    tenantId: fc.string({ minLength: 1 }),
    ownerId: fc.string({ minLength: 1 }),
    visibility: fc.constantFrom('public', 'private', 'shared'),
    memberIds: fc.option(fc.array(fc.string()), { nil: undefined }),
  });

  const workflowInputArb = fc.record({
    id: fc.string({ minLength: 1 }),
    tenantId: fc.string({ minLength: 1 }),
    ownerId: fc.string({ minLength: 1 }),
    status: fc.constantFrom('draft', 'active', 'paused', 'archived'),
    isTemplate: fc.option(fc.boolean(), { nil: undefined }),
  });

  const userInputArb = fc.record({
    id: fc.string({ minLength: 1 }),
    tenantId: fc.string({ minLength: 1 }),
    userId: fc.string({ minLength: 1 }),
    roles: fc.array(fc.string()),
  });

  it('toAssetInstance always returns __typename "Asset" and preserves all fields', () => {
    fc.assert(
      fc.property(assetInputArb, (input) => {
        const result = toAssetInstance(input);
        return (
          result.__typename === 'Asset' &&
          result.id === input.id &&
          result.tenantId === input.tenantId &&
          result.ownerId === input.ownerId &&
          result.status === input.status &&
          result.isPublished === input.isPublished
        );
      })
    );
  });

  it('toCollectionInstance always returns __typename "Collection" and preserves all fields', () => {
    fc.assert(
      fc.property(collectionInputArb, (input) => {
        const result = toCollectionInstance(input);
        return (
          result.__typename === 'Collection' &&
          result.id === input.id &&
          result.tenantId === input.tenantId &&
          result.ownerId === input.ownerId &&
          result.visibility === input.visibility &&
          result.memberIds === input.memberIds
        );
      })
    );
  });

  it('toWorkflowInstance always returns __typename "Workflow" and preserves all fields', () => {
    fc.assert(
      fc.property(workflowInputArb, (input) => {
        const result = toWorkflowInstance(input);
        return (
          result.__typename === 'Workflow' &&
          result.id === input.id &&
          result.tenantId === input.tenantId &&
          result.ownerId === input.ownerId &&
          result.status === input.status &&
          result.isTemplate === input.isTemplate
        );
      })
    );
  });

  it('toUserInstance always returns __typename "User" and preserves all fields', () => {
    fc.assert(
      fc.property(userInputArb, (input) => {
        const result = toUserInstance(input);
        return (
          result.__typename === 'User' &&
          result.id === input.id &&
          result.tenantId === input.tenantId &&
          result.userId === input.userId &&
          result.roles.length === input.roles.length &&
          result.roles.every((r, i) => r === input.roles[i])
        );
      })
    );
  });
});
