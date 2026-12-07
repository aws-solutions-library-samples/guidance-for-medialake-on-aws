import { describe, expect, it } from 'vitest';
import { isFieldVisible } from '../../utils/fieldVisibility';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';

const field = (visibleWhen?: unknown) =>
  ({ name: 'x', type: 'text', label: 'X', visibleWhen }) as unknown as NodeFieldDescriptor;

describe('isFieldVisible', () => {
  it('shows a field with no rule', () => {
    expect(isFieldVisible(field(), {})).toBe(true);
  });

  it('equals is strict', () => {
    expect(isFieldVisible(field({ field: 'm', equals: 'page' }), { m: 'page' })).toBe(true);
    expect(isFieldVisible(field({ field: 'm', equals: 1 }), { m: '1' })).toBe(false);
  });

  it('in matches any listed value', () => {
    const f = field({ field: 'm', in: ['cursor', 'page'] });
    expect(isFieldVisible(f, { m: 'cursor' })).toBe(true);
    expect(isFieldVisible(f, { m: 'page' })).toBe(true);
    expect(isFieldVisible(f, { m: 'none' })).toBe(false);
    expect(isFieldVisible(f, {})).toBe(false);
  });
});
