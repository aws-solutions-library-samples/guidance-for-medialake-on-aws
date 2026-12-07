/**
 * Password reset goes through the Media Lake API, never straight to Cognito.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ApiError, type ApiErrorResponseBody } from '@/shared/api';

const post = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { post },
}));
// Fails the test if anything reaches for Cognito's password operations.
vi.mock('aws-amplify/auth', () => {
  throw new Error('password reset must not use the Cognito SDK');
});

import { confirmPasswordReset, requestPasswordReset } from '../api/passwordApi';

function apiError(status: number, code: string): ApiError {
  return new ApiError({ status, error: { code, message: code } } as ApiErrorResponseBody);
}

beforeEach(() => post.mockReset().mockResolvedValue({}));

describe('requestPasswordReset', () => {
  it('asks the public route without credentials', async () => {
    await requestPasswordReset('  someone@example.com ');
    expect(post).toHaveBeenCalledWith(
      'password-reset/request',
      { email: 'someone@example.com' },
      { skipAuth: true, suppressGlobalError: true }
    );
  });

  it('reports throttling', async () => {
    post.mockRejectedValueOnce(apiError(429, 'TOO_MANY_ATTEMPTS'));
    await expect(requestPasswordReset('a@example.com')).rejects.toMatchObject({
      userFacingMessage: 'Too many attempts. Please try again later.',
      isRetryable: true,
    });
  });
});

describe('confirmPasswordReset', () => {
  it('sends the code without spaces', async () => {
    await confirmPasswordReset('a@example.com', ' 123 456 ', 'N3w-Password!');
    expect(post).toHaveBeenCalledWith(
      'password-reset/confirm',
      { email: 'a@example.com', code: '123456', newPassword: 'N3w-Password!' },
      { skipAuth: true, suppressGlobalError: true }
    );
  });

  it.each([
    ['INVALID_CODE', 'INVALID_CODE'],
    ['PASSWORD_POLICY_VIOLATION', 'INVALID_CREDENTIALS'],
    ['INTERNAL_ERROR', 'UNKNOWN_ERROR'],
  ])('maps %s to an auth error', async (code, authCode) => {
    post.mockRejectedValueOnce(apiError(code === 'INTERNAL_ERROR' ? 500 : 400, code));
    await expect(confirmPasswordReset('a@example.com', '123456', 'x')).rejects.toMatchObject({
      code: authCode,
    });
  });
});
