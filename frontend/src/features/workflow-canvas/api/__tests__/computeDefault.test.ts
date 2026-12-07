/**
 * compute.default reaches the panel in camelCase (the API keeps `default` objects as
 * served, so it arrives snake_case).
 */
import { describe, expect, it } from 'vitest';
import { withCamelComputeDefault } from '../nodeHooks';

describe('withCamelComputeDefault', () => {
  it('camelizes the sizing keys and leaves the rest alone', () => {
    const out = withCamelComputeDefault({
      nodeId: 'text-proxy',
      compute: {
        type: 'lambda',
        default: {
          profile: 'BACKGROUND',
          memory_mb: 1024,
          timeout_seconds: 120,
          ephemeral_mb: 512,
        },
        options: [{ profile: 'VCPU_1', memoryMb: 1769 }],
      },
    });
    expect(out.compute).toEqual({
      type: 'lambda',
      default: { profile: 'BACKGROUND', memoryMb: 1024, timeoutSeconds: 120, ephemeralMb: 512 },
      options: [{ profile: 'VCPU_1', memoryMb: 1769 }],
    });
  });

  it('passes a version without compute through unchanged', () => {
    const v = { nodeId: 'webhook-trigger', compute: null };
    expect(withCamelComputeDefault(v)).toBe(v);
  });
});
