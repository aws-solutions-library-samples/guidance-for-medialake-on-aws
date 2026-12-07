/**
 * Tests for the Models Service caller-authorization helper.
 *
 * Mirrors the semantics of the shared Python authority
 * (shared_utilities.permissions.permission_granted) plus the Models-Service
 * bypass rules (service/IAM principals, admins).
 */

import { describe, it, expect } from 'vitest';
import {
    permissionGranted,
    isAuthorized,
    MODEL_PERMISSIONS,
    type Caller,
} from '../domain/authorization.js';

describe('permissionGranted', () => {
    it('grants on an exact resource:action match', () => {
        expect(permissionGranted(['models.aliases:create'], 'models.aliases:create')).toBe(true);
    });

    it('grants via the action wildcard on the same resource', () => {
        expect(permissionGranted(['models.aliases:*'], 'models.aliases:create')).toBe(true);
        expect(permissionGranted(['models:*'], 'models:invoke')).toBe(true);
    });

    it('grants via the hierarchy wildcard (parent.*) for sub-resources', () => {
        expect(permissionGranted(['models.*:create'], 'models.aliases:create')).toBe(true);
        expect(permissionGranted(['models.*:*'], 'models:invoke')).toBe(true);
    });

    it('grants via the global tenant wildcard for non-platform resources', () => {
        expect(permissionGranted(['*:*'], 'models:invoke')).toBe(true);
        expect(permissionGranted(['*:create'], 'models.aliases:create')).toBe(true);
    });

    it('does not grant a different action', () => {
        expect(permissionGranted(['models.aliases:read'], 'models.aliases:create')).toBe(false);
    });

    it('does not grant a different resource', () => {
        expect(permissionGranted(['assets:read'], 'models:invoke')).toBe(false);
        expect(permissionGranted(['models:invoke'], 'models.aliases:create')).toBe(false);
    });

    it('honors the platform carve-out (a bare * never grants platform)', () => {
        expect(permissionGranted(['*:*'], 'platform.tenants:read')).toBe(false);
        expect(permissionGranted(['platform.*:read'], 'platform.tenants:read')).toBe(true);
    });

    it('ignores malformed scopes and required strings', () => {
        expect(permissionGranted([''], 'models:invoke')).toBe(false);
        expect(permissionGranted(['no-colon'], 'models:invoke')).toBe(false);
        expect(permissionGranted(['models:invoke'], 'no-colon')).toBe(false);
    });
});

describe('isAuthorized', () => {
    const base: Caller = { userId: 'u-1', isAdmin: false, permissions: [] };

    it('allows a service/IAM principal (no Cognito userId)', () => {
        const svc: Caller = { userId: '', isAdmin: false, permissions: [] };
        expect(isAuthorized(svc, MODEL_PERMISSIONS.ALIAS_CREATE)).toBe(true);
    });

    it('allows an admin regardless of scopes', () => {
        expect(isAuthorized({ ...base, isAdmin: true }, MODEL_PERMISSIONS.ALIAS_DELETE)).toBe(true);
    });

    it('allows a user holding the required scope', () => {
        expect(
            isAuthorized({ ...base, permissions: ['models.aliases:*'] }, MODEL_PERMISSIONS.ALIAS_UPDATE),
        ).toBe(true);
    });

    it('denies a user lacking the required scope', () => {
        expect(
            isAuthorized({ ...base, permissions: ['assets:read'] }, MODEL_PERMISSIONS.ALIAS_CREATE),
        ).toBe(false);
    });

    it('tolerates an undefined permissions array', () => {
        const noScopes = { userId: 'u-9', isAdmin: false } as Caller;
        expect(isAuthorized(noScopes, MODEL_PERMISSIONS.INVOKE)).toBe(false);
    });
});
