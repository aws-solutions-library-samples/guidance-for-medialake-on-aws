/**
 * Pick the message for a failed single-user admin action.
 *
 * The users API answers with stable error codes. Several mean "this will never
 * succeed as asked" (the account is shared with another tenant, you targeted
 * yourself, the email is taken), and telling the admin to "try again" for those
 * sends them in a loop. Unknown codes keep the generic message.
 */
import { ApiError } from '@/shared/api';

const CODE_TO_KEY: Record<string, string> = {
  MULTI_TENANT_IDENTITY: 'USERS.ERRORS.MULTI_TENANT_IDENTITY',
  SELF_TARGET: 'USERS.ERRORS.SELF_TARGET',
  USER_ALREADY_EXISTS: 'USERS.ERRORS.USER_ALREADY_EXISTS',
  INVALID_TENANT: 'USERS.ERRORS.INVALID_TENANT',
  TENANT_NOT_ACTIVE: 'USERS.ERRORS.TENANT_NOT_ACTIVE',
  NOT_FOUND: 'USERS.ERRORS.NOT_FOUND',
  SERVICE_UNAVAILABLE: 'USERS.ERRORS.SERVICE_UNAVAILABLE',
  FORBIDDEN: 'USERS.ERRORS.FORBIDDEN',
  EMAIL_QUOTA_EXCEEDED: 'USERS.ERRORS.EMAIL_QUOTA_EXCEEDED',
};

export function actionErrorKey(error: unknown): string {
  if (ApiError.isApiError(error)) {
    const key = CODE_TO_KEY[String(error.code)];
    if (key) return key;
  }
  return 'USERS.ACTION_FAILED';
}
