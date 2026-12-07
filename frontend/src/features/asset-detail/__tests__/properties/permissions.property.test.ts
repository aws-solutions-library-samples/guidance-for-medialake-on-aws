/**
 * Permissions Property Tests
 *
 * Property-based tests for field editability based on permissions.
 *
 * Field Editability Based on Permissions
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  isFieldEditable,
  parsePermissions,
  createReadOnlyPermissions,
  createFullAccessPermissions,
} from '../../utils/permission-helpers';
import type { AssetPermissions } from '../../types';

describe('Permissions Property Tests', () => {
  /**
   * Field Editability Based on Permissions
   *
   * For any metadata field, the field SHALL be editable if and only if
   * the field name is included in the asset's editableFields permission array.
   */
  describe('Field Editability Based on Permissions', () => {
    // Arbitrary for generating field names
    const fieldNameArb = fc
      .string({ minLength: 1, maxLength: 20 })
      .filter((s) => /^[a-zA-Z_][a-zA-Z0-9_]*$/.test(s));

    // Arbitrary for generating permissions objects
    const permissionsArb: fc.Arbitrary<AssetPermissions> = fc.record({
      canEdit: fc.boolean(),
      canDelete: fc.boolean(),
      canShare: fc.boolean(),
      canDownload: fc.boolean(),
      editableFields: fc.array(fieldNameArb, { minLength: 0, maxLength: 10 }),
    });

    it('should return true only when field is in editableFields and canEdit is true', () => {
      fc.assert(
        fc.property(fieldNameArb, permissionsArb, (fieldName, permissions) => {
          const result = isFieldEditable(fieldName, permissions);

          // Field is editable if and only if:
          // 1. canEdit is true AND
          // 2. fieldName is in editableFields
          const expected = permissions.canEdit && permissions.editableFields.includes(fieldName);

          expect(result).toBe(expected);
        }),
        { numRuns: 100 }
      );
    });

    it('should return false when canEdit is false regardless of editableFields', () => {
      fc.assert(
        fc.property(
          fieldNameArb,
          fc.array(fieldNameArb, { minLength: 1, maxLength: 10 }),
          (fieldName, editableFields) => {
            const permissions: AssetPermissions = {
              canEdit: false,
              canDelete: false,
              canShare: false,
              canDownload: true,
              editableFields: [...editableFields, fieldName], // Include the field
            };

            // Even though field is in editableFields, canEdit is false
            expect(isFieldEditable(fieldName, permissions)).toBe(false);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should return false when field is not in editableFields even if canEdit is true', () => {
      fc.assert(
        fc.property(
          fieldNameArb,
          fc.array(fieldNameArb, { minLength: 0, maxLength: 10 }),
          (fieldName, editableFields) => {
            // Ensure fieldName is NOT in editableFields
            const filteredFields = editableFields.filter((f) => f !== fieldName);

            const permissions: AssetPermissions = {
              canEdit: true,
              canDelete: true,
              canShare: true,
              canDownload: true,
              editableFields: filteredFields,
            };

            expect(isFieldEditable(fieldName, permissions)).toBe(false);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should return true when field is in editableFields and canEdit is true', () => {
      fc.assert(
        fc.property(
          fieldNameArb,
          fc.array(fieldNameArb, { minLength: 0, maxLength: 10 }),
          (fieldName, otherFields) => {
            const permissions: AssetPermissions = {
              canEdit: true,
              canDelete: true,
              canShare: true,
              canDownload: true,
              editableFields: [...otherFields, fieldName], // Include the field
            };

            expect(isFieldEditable(fieldName, permissions)).toBe(true);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should handle read-only permissions correctly', () => {
      fc.assert(
        fc.property(fieldNameArb, (fieldName) => {
          const permissions = createReadOnlyPermissions();

          // Read-only permissions should never allow editing
          expect(isFieldEditable(fieldName, permissions)).toBe(false);
          expect(permissions.canEdit).toBe(false);
          expect(permissions.editableFields).toHaveLength(0);
        }),
        { numRuns: 100 }
      );
    });

    it('should handle full access permissions correctly for standard fields', () => {
      const standardFields = ['title', 'description', 'tags', 'customFields'];

      standardFields.forEach((fieldName) => {
        const permissions = createFullAccessPermissions();

        expect(isFieldEditable(fieldName, permissions)).toBe(true);
      });
    });

    it('should parse JWT claims correctly for owners', () => {
      fc.assert(
        fc.property(fc.uuid(), (userId) => {
          const claims = {
            sub: userId,
            permissions: [],
            roles: [],
          };

          // User is the owner
          const permissions = parsePermissions(claims, userId);

          expect(permissions.canEdit).toBe(true);
          expect(permissions.canDelete).toBe(true);
          expect(permissions.editableFields).toContain('title');
          expect(permissions.editableFields).toContain('description');
          expect(permissions.editableFields).toContain('tags');
          expect(permissions.editableFields).toContain('customFields');
        }),
        { numRuns: 100 }
      );
    });

    it('should parse JWT claims correctly for non-owners without roles', () => {
      fc.assert(
        fc.property(fc.uuid(), fc.uuid(), (userId, ownerId) => {
          // Ensure different IDs
          fc.pre(userId !== ownerId);

          const claims = {
            sub: userId,
            permissions: [],
            roles: [],
          };

          const permissions = parsePermissions(claims, ownerId);

          // Non-owner without roles should have limited permissions
          expect(permissions.canEdit).toBe(false);
          expect(permissions.canDelete).toBe(false);
          expect(permissions.editableFields).toHaveLength(0);
        }),
        { numRuns: 100 }
      );
    });

    it('should parse JWT claims correctly for admins', () => {
      fc.assert(
        fc.property(
          fc.uuid(),
          fc.uuid(),
          fc.constantFrom('admin', 'administrator'),
          (userId, ownerId, adminRole) => {
            // Ensure different IDs
            fc.pre(userId !== ownerId);

            const claims = {
              sub: userId,
              permissions: [],
              roles: [adminRole],
            };

            const permissions = parsePermissions(claims, ownerId);

            // Admin should have full permissions
            expect(permissions.canEdit).toBe(true);
            expect(permissions.canDelete).toBe(true);
            expect(permissions.canShare).toBe(true);
            expect(permissions.editableFields).toContain('customFields');
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should parse JWT claims correctly for editors', () => {
      fc.assert(
        fc.property(fc.uuid(), fc.uuid(), (userId, ownerId) => {
          // Ensure different IDs
          fc.pre(userId !== ownerId);

          const claims = {
            sub: userId,
            permissions: [],
            roles: ['editor'],
          };

          const permissions = parsePermissions(claims, ownerId);

          // Editor should be able to edit but not delete
          expect(permissions.canEdit).toBe(true);
          expect(permissions.canDelete).toBe(false);
          expect(permissions.editableFields).toContain('title');
          expect(permissions.editableFields).toContain('description');
          expect(permissions.editableFields).toContain('tags');
          // Editors cannot edit customFields
          expect(permissions.editableFields).not.toContain('customFields');
        }),
        { numRuns: 100 }
      );
    });
  });
});
