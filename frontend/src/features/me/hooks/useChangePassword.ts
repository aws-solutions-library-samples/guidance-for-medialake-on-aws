/**
 * Change the signed-in user's password through the Me API
 * (`POST me/account/change-password`).
 *
 * The server calls Cognito ChangePassword with the user's own access token, so the
 * browser never calls Cognito's password operations.
 */

import { useMutation } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { passwordErrorCode } from '@/features/auth/api/passwordApi';
import type { ChangePasswordRequest } from '../types/me.types';

/** Why a password change failed, for choosing the message to show. */
export type ChangePasswordFailure =
  | 'WRONG_CURRENT_PASSWORD'
  | 'PASSWORD_POLICY'
  | 'TOO_MANY_ATTEMPTS'
  | 'FAILED';

/** Classify an error from {@link useChangePassword}. */
export function changePasswordFailure(error: unknown): ChangePasswordFailure {
  switch (passwordErrorCode(error)) {
    case 'INVALID_CURRENT_PASSWORD':
      return 'WRONG_CURRENT_PASSWORD';
    case 'PASSWORD_POLICY_VIOLATION':
      return 'PASSWORD_POLICY';
    case 'TOO_MANY_ATTEMPTS':
      return 'TOO_MANY_ATTEMPTS';
    default:
      return 'FAILED';
  }
}

export function useChangePassword() {
  return useMutation<void, unknown, ChangePasswordRequest>({
    mutationFn: async (request) => {
      await api.post('me/account/change-password', request, { suppressGlobalError: true });
    },
    // Never resend, not even after a 5xx or a lost response: if Cognito already changed
    // the password, the retry would send the now-old one, fail as a wrong current
    // password and count toward the lockout.
    retry: false,
  });
}
