import { describe, expect, it } from 'vitest';
import { displayStatus } from '../utils/displayStatus';
import type { WebhookEndpoint } from '../types';

const base = {
  endpointId: 'whk_x',
  url: '',
  kind: 'callback',
  target: {},
  auth: { mode: 'all', verifiers: [] },
  secrets: [],
  mapping: { params: {} },
  description: '',
  configVersion: 1,
} as unknown as WebhookEndpoint;

describe('displayStatus', () => {
  it('trusts the server flag first', () => {
    expect(displayStatus({ ...base, status: 'active', expiresAt: 10, expired: true }, 5)).toBe(
      'expired'
    );
    expect(displayStatus({ ...base, status: 'active', expiresAt: 1, expired: false }, 5)).toBe(
      'active'
    );
  });

  it('falls back to the clock when the response predates the flag', () => {
    expect(displayStatus({ ...base, status: 'active', expiresAt: 1 }, 5)).toBe('expired');
    expect(displayStatus({ ...base, status: 'active', expiresAt: 10 }, 5)).toBe('active');
    expect(displayStatus({ ...base, status: 'active', expiresAt: null }, 5)).toBe('active');
  });

  it('never turns a revoked endpoint into merely expired', () => {
    expect(displayStatus({ ...base, status: 'revoked', expiresAt: 1, expired: true }, 5)).toBe(
      'revoked'
    );
  });
});
