import { describe, expect, it } from 'vitest';
import { integrationIdFromValue, unboundRequiredIntegrationFields } from '../integrationReference';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';

const field = (over: Record<string, unknown>): NodeFieldDescriptor =>
  ({
    label: String(over.name),
    required: false,
    supportsVariables: false,
    ...over,
  }) as unknown as NodeFieldDescriptor;

describe('integrationIdFromValue', () => {
  it('reads the bare id the canvas stores', () => {
    expect(integrationIdFromValue('int-eu')).toBe('int-eu');
  });

  it('reads a tagged object, as the deploy does', () => {
    expect(integrationIdFromValue({ integrationId: 'int-eu' })).toBe('int-eu');
  });

  it.each([undefined, null, '', '   ', {}, { integrationId: '' }, 42])(
    'treats %j as unbound',
    (value) => {
      expect(integrationIdFromValue(value)).toBeNull();
    }
  );
});

describe('unboundRequiredIntegrationFields', () => {
  const fields = [
    field({ name: 'required_key', type: 'integration_reference', required: true }),
    field({ name: 'optional_key', type: 'integration_reference', required: false }),
    field({ name: 'required_text', type: 'text', required: true }),
  ];

  it('names only required integration fields with nothing bound', () => {
    expect(unboundRequiredIntegrationFields(fields, {})).toEqual(['required_key']);
  });

  it('is empty once the required field is bound', () => {
    expect(unboundRequiredIntegrationFields(fields, { required_key: 'int-eu' })).toEqual([]);
  });

  it('skips fields the caller reports as hidden', () => {
    expect(unboundRequiredIntegrationFields(fields, {}, () => false)).toEqual([]);
  });
});
