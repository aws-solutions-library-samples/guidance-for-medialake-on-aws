import { describe, expect, it } from 'vitest';
import { describeWebhookError } from '../utils/describeError';

const t = (key: string) => key;

class FakeApiError extends Error {
  constructor(
    readonly code: string,
    message: string
  ) {
    super(message);
  }
}

describe('describeWebhookError', () => {
  it('leads with the sentence for a known code and keeps the server detail', () => {
    const err = new FakeApiError('MAPPING_INVALID', "'issue.[key': Invalid jmespath expression");
    expect(describeWebhookError(err, t, 'WEBHOOKS.ERRORS.UPDATE')).toBe(
      "WEBHOOKS.ERRORS.CODES.MAPPING_INVALID 'issue.[key': Invalid jmespath expression"
    );
  });

  it('does not repeat a detail that is only the code', () => {
    const err = new FakeApiError('FORBIDDEN', 'forbidden');
    expect(describeWebhookError(err, t, 'x')).toBe('WEBHOOKS.ERRORS.CODES.FORBIDDEN');
  });

  it('falls back to the message, then the caller key', () => {
    expect(describeWebhookError(new Error('boom'), t, 'FALLBACK')).toBe('boom');
    expect(describeWebhookError(undefined, t, 'FALLBACK')).toBe('FALLBACK');
    expect(describeWebhookError(new FakeApiError('SOMETHING_NEW', 'detail'), t, 'F')).toBe(
      'detail'
    );
  });
});
