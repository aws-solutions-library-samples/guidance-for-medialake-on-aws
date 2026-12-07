/**
 * Tests for Users Service TypeScript types.
 *
 * Validates that the type interfaces match the expected API contract.
 */
import { describe, it, expect } from 'vitest';
import type {
  UserSummary,
  UserDetail,
  CreateUserInput,
  UpdateUserInput,
  BatchResult,
} from '../types/users.types';

describe('Users Types', () => {
  it('UserSummary has required fields', () => {
    const user: UserSummary = {
      userId: 'abc-123',
      email: 'test@example.com',
      userStatus: 'CONFIRMED',
      enabled: true,
      tenantId: 'default',
      createdAt: '2026-01-01T00:00:00Z',
      updatedAt: '2026-01-01T00:00:00Z',
    };
    expect(user.userId).toBe('abc-123');
    expect(user.email).toBe('test@example.com');
    expect(user.enabled).toBe(true);
  });

  it('UserSummary supports optional name fields', () => {
    const user: UserSummary = {
      userId: 'abc-123',
      email: 'test@example.com',
      givenName: 'John',
      familyName: 'Doe',
      userStatus: 'CONFIRMED',
      enabled: true,
      tenantId: 'default',
      createdAt: '2026-01-01T00:00:00Z',
      updatedAt: '2026-01-01T00:00:00Z',
    };
    expect(user.givenName).toBe('John');
    expect(user.familyName).toBe('Doe');
    expect(user.createdAt).toBe('2026-01-01T00:00:00Z');
  });

  it('UserDetail extends UserSummary (teams come from the Teams API)', () => {
    const user: UserDetail = {
      userId: 'abc-123',
      email: 'test@example.com',
      userStatus: 'CONFIRMED',
      enabled: true,
      tenantId: 'default',
      createdAt: '2026-01-01T00:00:00Z',
      updatedAt: '2026-01-01T00:00:00Z',
      lastModified: '2026-01-02T00:00:00Z',
    };
    expect(user.lastModified).toBe('2026-01-02T00:00:00Z');
    expect(user.tenantId).toBe('default');
  });

  it('CreateUserInput requires email', () => {
    const input: CreateUserInput = {
      email: 'new@example.com',
      tenantId: 'default',
    };
    expect(input.email).toBe('new@example.com');
    expect(input.givenName).toBeUndefined();
    expect(input.role).toBeUndefined();
  });

  it('CreateUserInput supports all optional fields', () => {
    const input: CreateUserInput = {
      email: 'new@example.com',
      tenantId: 'default',
      givenName: 'Jane',
      familyName: 'Smith',
      role: 'none',
    };
    expect(input.givenName).toBe('Jane');
    expect(input.role).toBe('none');
  });

  it('UpdateUserInput has optional name fields', () => {
    const input: UpdateUserInput = {
      givenName: 'Updated',
    };
    expect(input.givenName).toBe('Updated');
    expect(input.familyName).toBeUndefined();
  });

  it('BatchResult has summary fields', () => {
    const result: BatchResult = {
      total: 5,
      successful: 3,
      failed: 2,
      results: [
        { userId: 'u1', status: 'success' },
        { userId: 'u2', status: 'error', error: { reason: 'USER_NOT_FOUND' } },
      ],
    };
    expect(result.total).toBe(5);
    expect(result.successful).toBe(3);
    expect(result.results).toHaveLength(2);
    expect(result.results[1].error?.reason).toBe('USER_NOT_FOUND');
  });
});
