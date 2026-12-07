/**
 * Auth Test Mocks - Public Exports
 *
 * Provides mock implementations and utilities for testing auth components.
 */

export {
  MockAuthProvider,
  createMockUser,
  createMockTokens,
  createMockChallenge,
  createSuccessMockProvider,
  createFailingMockProvider,
  createMFAChallengeMockProvider,
  createNewPasswordChallengeMockProvider,
  createUnauthenticatedMockProvider,
} from './MockAuthProvider';

export type { MockAuthConfig, MockMethodBehavior, MockCallRecord } from './MockAuthProvider';
