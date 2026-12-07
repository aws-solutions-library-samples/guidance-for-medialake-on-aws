/**
 * Authorization i18n Tests
 *
 * Tests for translation key parity and completeness.
 */

import { describe, it, expect, beforeAll } from 'vitest';
import * as fc from 'fast-check';

// JSON imports - loaded before tests run
let enTranslations: Record<string, string>;
let frTranslations: Record<string, string>;

/** Flatten nested JSON into dot-notation keys (matching i18next namespace resolution). */
function flattenTranslations(obj: Record<string, unknown>, prefix = ''): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(obj)) {
    const fullKey = prefix ? `${prefix}.${key}` : key;
    if (typeof value === 'string') {
      result[fullKey] = value;
    } else if (typeof value === 'object' && value !== null) {
      Object.assign(result, flattenTranslations(value as Record<string, unknown>, fullKey));
    }
  }
  return result;
}

beforeAll(async () => {
  const enRaw = (await import('../../i18n/locales/en/authorization.json')).default;
  const frRaw = (await import('../../i18n/locales/fr/authorization.json')).default;
  // Keys are resolved within the `authorization` i18next namespace at runtime,
  // so translation keys carry NO namespace prefix (e.g. `ERRORS.NOT_AUTHORIZED`).
  // `useAuthorizationI18n` calls `useI18n('authorization')`, which scopes t()
  // already; the old 'AUTHORIZATION.'-prefixed flatten made prefixed constants
  // pass here while rendering raw keys at runtime.
  enTranslations = flattenTranslations(enRaw);
  frTranslations = flattenTranslations(frRaw);
});
import {
  Actions,
  Subjects,
  Roles,
  ActionTranslationKeys,
  SubjectTranslationKeys,
  RoleTranslationKeys,
  PermissionErrorKeys,
} from '../constants';

describe('Authorization i18n', () => {
  /**
   * i18n Key Parity
   *
   * For any key K in the EN locale file, there SHALL exist a key K
   * in the FR locale file with a non-empty value.
   */
  describe('i18n Key Parity', () => {
    it('FR has all EN keys', () => {
      const enKeys = Object.keys(enTranslations);
      const frKeys = Object.keys(frTranslations);
      const missingInFr = enKeys.filter((key) => !frKeys.includes(key));
      expect(missingInFr).toEqual([]);
    });

    it('EN has all FR keys', () => {
      const enKeys = Object.keys(enTranslations);
      const frKeys = Object.keys(frTranslations);
      const missingInEn = frKeys.filter((key) => !enKeys.includes(key));
      expect(missingInEn).toEqual([]);
    });

    it('no empty values in EN', () => {
      const emptyKeys = Object.keys(enTranslations).filter((key) => !enTranslations[key]?.trim());
      expect(emptyKeys).toEqual([]);
    });

    it('no empty values in FR', () => {
      const emptyKeys = Object.keys(frTranslations).filter((key) => !frTranslations[key]?.trim());
      expect(emptyKeys).toEqual([]);
    });
  });

  /**
   * i18n Interpolation Consistency
   *
   * For any translation with interpolation variables in EN,
   * the FR translation SHALL contain the same interpolation variables.
   */
  describe('i18n Interpolation Consistency', () => {
    const extractInterpolations = (text: string): string[] => {
      const matches = text.match(/\{\{(\w+)\}\}/g) || [];
      return matches.sort();
    };

    it('interpolation variables match between EN and FR', () => {
      for (const key of Object.keys(enTranslations)) {
        const enValue = enTranslations[key];
        const frValue = frTranslations[key];

        if (frValue) {
          const enVars = extractInterpolations(enValue);
          const frVars = extractInterpolations(frValue);

          expect(frVars).toEqual(enVars);
        }
      }
    });
  });

  /**
   * Translation Key Mapping Completeness
   *
   * For any action A in Actions constant, ActionTranslationKeys[A] SHALL be defined.
   * For any subject S in Subjects constant, SubjectTranslationKeys[S] SHALL be defined.
   */
  describe('Translation Key Mapping Completeness', () => {
    it('all actions have translation keys', () => {
      fc.assert(
        fc.property(fc.constantFrom(...Object.values(Actions)), (action) => {
          const key = ActionTranslationKeys[action];
          return key !== undefined && key.length > 0;
        })
      );
    });

    it('all action translation keys exist in EN locale', () => {
      for (const action of Object.values(Actions)) {
        const key = ActionTranslationKeys[action];
        expect(enTranslations[key]).toBeDefined();
      }
    });

    it('all subjects have translation keys', () => {
      fc.assert(
        fc.property(fc.constantFrom(...Object.values(Subjects)), (subject) => {
          const key = SubjectTranslationKeys[subject];
          return key !== undefined && key.length > 0;
        })
      );
    });

    it('all subject translation keys exist in EN locale', () => {
      for (const subject of Object.values(Subjects)) {
        const key = SubjectTranslationKeys[subject];
        expect(enTranslations[key]).toBeDefined();
      }
    });

    it('all roles have translation keys', () => {
      fc.assert(
        fc.property(fc.constantFrom(...Object.values(Roles)), (role) => {
          const key = RoleTranslationKeys[role];
          return key !== undefined && key.length > 0;
        })
      );
    });

    it('all role translation keys exist in EN locale', () => {
      for (const role of Object.values(Roles)) {
        const key = RoleTranslationKeys[role];
        expect(enTranslations[key]).toBeDefined();
      }
    });

    it('all error keys exist in EN locale', () => {
      for (const errorKey of Object.values(PermissionErrorKeys)) {
        expect(enTranslations[errorKey]).toBeDefined();
      }
    });
  });

  describe('Translation key naming convention', () => {
    it('all keys use SCREAMING_SNAKE_CASE', () => {
      const screaming_snake_case = /^[A-Z][A-Z0-9]*(\.[A-Z][A-Z0-9_]*)*$/;

      for (const key of Object.keys(enTranslations)) {
        expect(key).toMatch(screaming_snake_case);
      }
    });

    it('all keys are namespace-relative (no redundant AUTHORIZATION prefix)', () => {
      // The i18n hook scopes to the `authorization` namespace, so a key that
      // embeds the namespace again would resolve to nothing at runtime.
      for (const key of Object.keys(enTranslations)) {
        expect(key.startsWith('AUTHORIZATION.')).toBe(false);
      }
    });

    it('all keys belong to a known top-level group', () => {
      const knownGroups = ['ACTIONS', 'SUBJECTS', 'ROLES', 'ERRORS'];
      for (const key of Object.keys(enTranslations)) {
        expect(knownGroups).toContain(key.split('.')[0]);
      }
    });
  });
});
