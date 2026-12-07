/**
 * Auth API Module
 *
 * Exports authenticated HTTP client utilities
 */

export {
  createAuthKy,
  createTokenInjectionHook,
  createUnauthorizedHandler,
  type AuthKyConfig,
  type AuthenticatedKyInstance,
} from './authKy';

export {
  requestPasswordReset,
  confirmPasswordReset,
  passwordErrorCode,
  type PasswordErrorCode,
} from './passwordApi';
