/**
 * What an API error toast says. Seen on dev4: starting a test from a past run
 * showed "COMMON.ERRORS.UNKNOWN". The keys carried a `COMMON.` prefix the
 * `common` namespace does not have, and with `returnEmptyString: false` the
 * empty default came back as the key itself.
 */
import { describe, it, expect, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import enCommon from '@/i18n/locales/en/common.json';

// Mimic the app's i18next setup: a missing key comes back as the key unless a
// non-empty default is given (returnEmptyString: false).
const lookup = (key: string): string | undefined =>
  key
    .split('.')
    .reduce<unknown>(
      (node, part) => (node as Record<string, unknown> | undefined)?.[part],
      enCommon
    ) as string | undefined;
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: { defaultValue?: string }) =>
      lookup(key) ?? (options?.defaultValue ? options.defaultValue : key),
  }),
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  toast: { error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

import { ApiError, API_ERROR_CODES, type ApiErrorCode } from '../errors';
import { getErrorMessageKey, useApiError } from '../useApiError';

const apiError = (code: string, message: string) =>
  new ApiError({
    status: 400,
    error: { code, message, correlationId: 'c-1', timestamp: '2026-12-11T00:00:00Z' },
  });

describe('API error messages', () => {
  it('maps only to keys the common namespace has', () => {
    for (const code of Object.values(API_ERROR_CODES) as ApiErrorCode[]) {
      const key = getErrorMessageKey(code);
      if (key) expect(lookup(key), `${code} -> ${key}`).toEqual(expect.any(String));
    }
  });

  it('gives a mapped code its own wording', () => {
    const { result } = renderHook(() => useApiError({ showToast: false, logError: false }));
    expect(result.current.getErrorMessage(apiError(API_ERROR_CODES.CONFLICT, 'raw'))).toBe(
      lookup('ERRORS.CONFLICT')
    );
  });

  it("keeps the server's message for a code with no wording of its own", () => {
    const { result } = renderHook(() => useApiError({ showToast: false, logError: false }));
    const message = result.current.getErrorMessage(
      apiError('PIPE_TEST_SOURCE_INPUT_UNAVAILABLE', 'That run kept no input to reuse.')
    );
    expect(message).toBe('That run kept no input to reuse.');
    expect(message).not.toMatch(/ERRORS\./);
  });
});
