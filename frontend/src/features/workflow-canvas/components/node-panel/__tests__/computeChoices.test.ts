/**
 * computeChoices — the step's Compute control in its compute type's words.
 */
import { describe, expect, it } from 'vitest';
import type { NodeComputeInfo } from '../../../api/nodeTypes';
import { computeChoiceId, computeChoices } from '../panelText';

const t = (key: string, o?: Record<string, unknown>) =>
  o ? `${key}(${Object.values(o).join(',')})` : key;

describe('computeChoices', () => {
  it('offers the Fargate tiers with the node memory kept where the tier allows it (AC 21c)', () => {
    const compute: NodeComputeInfo = {
      type: 'fargate',
      default: { vcpu: 4, memoryMb: 8192, timeoutSeconds: 14400 },
      options: [
        { vcpu: 1, minMemoryMb: 2048, maxMemoryMb: 8192 },
        { vcpu: 2, minMemoryMb: 4096, maxMemoryMb: 16384 },
        { vcpu: 4, minMemoryMb: 8192, maxMemoryMb: 30720 },
      ],
    };
    const items = computeChoices(compute, t);
    expect(items.map((i) => i.id)).toEqual(['default', 'vcpu:1', 'vcpu:2']);
    expect(items[2]!.choice).toEqual({ vcpu: 2, memoryMb: 8192 });
    expect(computeChoiceId(items, { vcpu: 2, memoryMb: 8192 })).toBe('vcpu:2');
  });

  it('leaves out the rung the node already runs at, and offers nothing for Batch', () => {
    const lambda: NodeComputeInfo = {
      type: 'lambda',
      default: { profile: 'VCPU_1', memoryMb: 1769 },
      options: [
        { profile: 'VCPU_1', memoryMb: 1769 },
        { profile: 'VCPU_2', memoryMb: 3538 },
      ],
    };
    expect(computeChoices(lambda, t).map((i) => i.id)).toEqual(['default', 'profile:VCPU_2']);
    expect(computeChoiceId(computeChoices(lambda, t), { profile: 'HEAVY' })).toBe('default');
    const batch: NodeComputeInfo = {
      type: 'batch',
      default: { vcpu: 4, memoryMb: 16384, gpuCount: 1 },
      options: [],
    };
    expect(computeChoices(batch, t)).toHaveLength(1);
    expect(computeChoices(null, t)).toEqual([]);
  });
});
