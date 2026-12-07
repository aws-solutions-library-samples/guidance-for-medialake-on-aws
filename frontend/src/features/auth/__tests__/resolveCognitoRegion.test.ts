/**
 * The Cognito region fallback must follow the user pool, not default to us-east-1.
 *
 * Environments now deploy outside us-east-1 (their CloudFront edge stays there);
 * a missing VITE_AWS_REGION used to send a eu-west-1 pool's sign-in to us-east-1.
 */

import { describe, expect, it } from 'vitest';

import { resolveCognitoRegion } from '../providers';

describe('resolveCognitoRegion', () => {
  it('prefers the configured region', () => {
    expect(resolveCognitoRegion('eu-west-1', 'us-east-1_abc')).toBe('eu-west-1');
  });

  it('derives the region from the user pool id', () => {
    expect(resolveCognitoRegion(undefined, 'eu-west-1_AbC123')).toBe('eu-west-1');
    expect(resolveCognitoRegion('', 'ap-southeast-2_x')).toBe('ap-southeast-2');
  });

  it('falls back to us-east-1 when nothing names a region', () => {
    expect(resolveCognitoRegion(undefined, '')).toBe('us-east-1');
    expect(resolveCognitoRegion(undefined, 'not-a-pool-id')).toBe('us-east-1');
  });
});
