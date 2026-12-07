/**
 * metadata-edit-model — pure helper tests.
 *
 * Field-level error extraction, 403 detection/message, candidate-outcome
 * interpretation — the logic behind the inline-edit save paths.
 */
import { describe, it, expect } from 'vitest';
import { ApiError } from '@/shared/api';
import {
  fieldErrorMessage,
  forbiddenMessage,
  isForbidden,
  landedAsCandidate,
} from '../metadata-edit-model';

const err = (status: number, code: string, extra: Record<string, unknown> = {}): ApiError =>
  new ApiError({
    status,
    error: {
      code,
      message: (extra.message as string) ?? `HTTP ${status}`,
      correlationId: 'c',
      timestamp: 't',
      ...extra,
    },
  });

describe('fieldErrorMessage', () => {
  it('matches a dotted namespace.field path', () => {
    const e = err(422, 'ASSET_VALIDATION_FAILED', {
      validationErrors: [{ field: 'descriptive.summary', message: 'too long' }],
    });
    expect(fieldErrorMessage(e, 'descriptive', 'summary')).toBe('too long');
  });

  it('matches a bare field name', () => {
    const e = err(422, 'ASSET_VALIDATION_FAILED', {
      validationErrors: [{ field: 'summary', message: 'bad' }],
    });
    expect(fieldErrorMessage(e, 'descriptive', 'summary')).toBe('bad');
  });

  it('returns null when no entry matches this field', () => {
    const e = err(422, 'ASSET_VALIDATION_FAILED', {
      validationErrors: [{ field: 'descriptive.other', message: 'x' }],
    });
    expect(fieldErrorMessage(e, 'descriptive', 'summary')).toBeNull();
  });

  it('returns null for a non-ApiError', () => {
    expect(fieldErrorMessage(new Error('boom'), 'descriptive', 'summary')).toBeNull();
  });
});

describe('isForbidden / forbiddenMessage', () => {
  it('detects a 403 FORBIDDEN', () => {
    expect(isForbidden(err(403, 'FORBIDDEN'))).toBe(true);
    expect(isForbidden(err(422, 'ASSET_VALIDATION_FAILED'))).toBe(false);
    expect(isForbidden(new Error('x'))).toBe(false);
  });

  it('surfaces the backend message, falling back when absent', () => {
    expect(forbiddenMessage(err(403, 'FORBIDDEN', { message: 'no grant' }), 'fb')).toBe('no grant');
    expect(forbiddenMessage(new Error(''), 'fb')).toBe('fb');
  });
});

describe('landedAsCandidate', () => {
  it('is true when the namespace result is candidate', () => {
    expect(
      landedAsCandidate(
        [{ namespace: 'descriptive', version: 5, state: 'candidate' }],
        'descriptive'
      )
    ).toBe(true);
  });

  it('is false when the namespace result is production', () => {
    expect(
      landedAsCandidate(
        [{ namespace: 'descriptive', version: 5, state: 'production' }],
        'descriptive'
      )
    ).toBe(false);
  });

  it('is false when no result exists for the namespace', () => {
    expect(landedAsCandidate([], 'descriptive')).toBe(false);
    expect(landedAsCandidate(undefined, 'descriptive')).toBe(false);
  });
});
