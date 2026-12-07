/**
 * Password reset through the Media Lake API.
 *
 * The browser never calls Cognito's password operations: a signed-out user asks
 * the public `password-reset/*` routes (backend/src/auth/password_reset), and a
 * signed-in user changes their password with `me/account/change-password`. Errors
 * come back as {@link AuthError}s, so the login page shows them like sign-in errors.
 */

import { api, ApiError } from '@/shared/api';
import { createAuthError, type AuthError } from '../types';

/** Server error codes the password routes return (besides the generic ones). */
export type PasswordErrorCode =
  | 'INVALID_CODE'
  | 'INVALID_CURRENT_PASSWORD'
  | 'PASSWORD_POLICY_VIOLATION'
  | 'TOO_MANY_ATTEMPTS';

/** The server's error code, or `TOO_MANY_ATTEMPTS` for a 429 from WAF or API Gateway. */
export function passwordErrorCode(error: unknown): PasswordErrorCode | null {
  if (!ApiError.isApiError(error)) return null;
  if (error.status === 429) return 'TOO_MANY_ATTEMPTS';
  const code = String(error.code);
  return code === 'INVALID_CODE' ||
    code === 'INVALID_CURRENT_PASSWORD' ||
    code === 'PASSWORD_POLICY_VIOLATION' ||
    code === 'TOO_MANY_ATTEMPTS'
    ? code
    : null;
}

function toAuthError(error: unknown): AuthError {
  const message = error instanceof Error ? error.message : String(error);
  const details = { code: passwordErrorCode(error) };
  switch (details.code) {
    case 'INVALID_CODE':
      return createAuthError('INVALID_CODE', message, { details });
    case 'PASSWORD_POLICY_VIOLATION':
      return createAuthError('INVALID_CREDENTIALS', message, {
        details,
        userFacingMessage: 'Password does not meet requirements.',
      });
    case 'TOO_MANY_ATTEMPTS':
      return createAuthError('UNKNOWN_ERROR', message, {
        details,
        isRetryable: true,
        userFacingMessage: 'Too many attempts. Please try again later.',
      });
    default:
      if (ApiError.isApiError(error) && error.code === 'NETWORK_ERROR') {
        return createAuthError('NETWORK_ERROR', message, { details });
      }
      return createAuthError('UNKNOWN_ERROR', message, { details });
  }
}

const PUBLIC = { skipAuth: true, suppressGlobalError: true } as const;

/**
 * Ask for a reset code. Resolves the same way whether or not the account exists;
 * rejects only for throttling, network or server failures.
 */
export async function requestPasswordReset(email: string): Promise<void> {
  try {
    await api.post('password-reset/request', { email: email.trim() }, PUBLIC);
  } catch (error) {
    throw toAuthError(error);
  }
}

/** Set a new password with the emailed code. */
export async function confirmPasswordReset(
  email: string,
  code: string,
  newPassword: string
): Promise<void> {
  try {
    await api.post(
      'password-reset/confirm',
      { email: email.trim(), code: code.replace(/\s/g, ''), newPassword },
      PUBLIC
    );
  } catch (error) {
    throw toAuthError(error);
  }
}
