/**
 * The Hub install placement follows the serving profile: a
 * Lambda profile installs on `lambda-container`, not on a SageMaker endpoint.
 */

import { describe, expect, it } from 'vitest';
import { HUB_PLACEMENT, hubPlacement } from '../api/runtimeHooks';
import { modelDisplayName } from '../utils/providerTypeLabel';

describe('hubPlacement', () => {
  it('uses the profile member for a Lambda profile', () => {
    const p = hubPlacement({
      driver: 'lambda-container',
      imageKey: 'lambda-runtime-v1#arm64',
      kind: 'lambda',
      billing: 'invocation_duration',
      memoryMb: 3072,
      timeoutSeconds: 120,
    });
    expect(p.members).toEqual([
      {
        locationId: 'home',
        profile: 'package',
        driver: 'lambda-container',
        imageKey: 'lambda-runtime-v1#arm64',
      },
    ]);
  });

  it('falls back to the endpoint member when the server reports no serving block', () => {
    expect(hubPlacement(undefined)).toBe(HUB_PLACEMENT);
  });
});

describe('modelDisplayName', () => {
  it.each([
    [
      'internal/huggingface/onnx-community/swin-tiny#default',
      'internal',
      'onnx-community/swin-tiny',
    ],
    [
      'internal/huggingface/Qwen/Qwen2.5-7B-Instruct#fp8',
      'internal',
      'Qwen/Qwen2.5-7B-Instruct#fp8',
    ],
    ['bedrock/amazon.nova-lite-v1:0', 'bedrock', 'amazon.nova-lite-v1:0'],
    ['my-alias', 'bedrock', 'my-alias'],
  ])('%s reads as %s', (id, provider, want) => {
    expect(modelDisplayName(id, provider)).toBe(want);
  });
});
