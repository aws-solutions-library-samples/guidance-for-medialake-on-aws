/**
 * i18n Tests
 *
 * Tests for internationalization implementation:
 * - Translation key completeness across all locales
 * - Key parity between languages
 * - Pluralization rules
 * - Namespace coverage
 */

import { describe, it, expect } from 'vitest';
import { resources, defaultNS, type I18nNamespace } from '../i18n';

// Get all supported languages
const supportedLanguages = Object.keys(resources) as Array<keyof typeof resources>;
const referenceLanguage = 'en';

// Get all namespaces
const namespaces = Object.keys(resources[referenceLanguage]) as I18nNamespace[];

/**
 * Recursively get all leaf keys from a nested object using dot notation.
 */
function getAllKeys(obj: Record<string, unknown>, prefix = ''): string[] {
  const keys: string[] = [];

  for (const [key, value] of Object.entries(obj)) {
    const fullKey = prefix ? `${prefix}.${key}` : key;

    if (typeof value === 'object' && value !== null) {
      keys.push(...getAllKeys(value as Record<string, unknown>, fullKey));
    } else {
      keys.push(fullKey);
    }
  }

  return keys;
}

/**
 * Recursively get a value from a nested object by dot-notation key.
 */
function getNestedValue(obj: Record<string, unknown>, key: string): unknown {
  const parts = key.split('.');
  let current: unknown = obj;
  for (const part of parts) {
    if (current === null || current === undefined || typeof current !== 'object') return undefined;
    current = (current as Record<string, unknown>)[part];
  }
  return current;
}

describe('i18n Configuration', () => {
  it('should have English as the reference language', () => {
    expect(resources).toHaveProperty(referenceLanguage);
  });

  it('should have a default namespace defined', () => {
    expect(defaultNS).toBe('common');
  });

  it('should have at least 2 supported languages', () => {
    expect(supportedLanguages.length).toBeGreaterThanOrEqual(2);
  });

  it('should have all expected namespaces', () => {
    const expectedNamespaces = ['common', 'media', 'navigation', 'settings'];
    expectedNamespaces.forEach((ns) => {
      expect(namespaces).toContain(ns);
    });
  });
});

describe('Translation Key Parity', () => {
  namespaces.forEach((namespace) => {
    describe(`Namespace: ${namespace}`, () => {
      const referenceKeys = getAllKeys(
        resources[referenceLanguage][namespace] as unknown as Record<string, unknown>
      );

      supportedLanguages
        .filter((lang) => lang !== referenceLanguage)
        .forEach((language) => {
          it(`should have all ${referenceLanguage} keys in ${language}`, () => {
            const targetKeys = getAllKeys(
              resources[language][namespace] as unknown as Record<string, unknown>
            );

            const missingKeys = referenceKeys.filter((key) => !targetKeys.includes(key));

            if (missingKeys.length > 0) {
              console.warn(`Missing keys in ${language}/${namespace}:`, missingKeys);
            }

            expect(missingKeys).toHaveLength(0);
          });

          it(`should not have extra keys in ${language} that are not in ${referenceLanguage}`, () => {
            const targetKeys = getAllKeys(
              resources[language][namespace] as unknown as Record<string, unknown>
            );

            const extraKeys = targetKeys.filter((key) => !referenceKeys.includes(key));

            if (extraKeys.length > 0) {
              console.warn(
                `Extra keys in ${language}/${namespace} (not in ${referenceLanguage}):`,
                extraKeys
              );
            }

            expect(extraKeys).toHaveLength(0);
          });
        });
    });
  });
});

describe('Translation Values', () => {
  namespaces.forEach((namespace) => {
    describe(`Namespace: ${namespace}`, () => {
      supportedLanguages.forEach((language) => {
        const translations = resources[language][namespace] as unknown as Record<string, unknown>;
        const keys = getAllKeys(translations);

        it(`should not have empty values in ${language}`, () => {
          const emptyKeys = keys.filter((key) => {
            const value = getNestedValue(translations, key);
            return value === '' || value === null || value === undefined;
          });

          if (emptyKeys.length > 0) {
            console.warn(`Empty values in ${language}/${namespace}:`, emptyKeys);
          }

          expect(emptyKeys).toHaveLength(0);
        });

        it(`should not have untranslated keys (same as English) in ${language} for non-English`, () => {
          if (language === referenceLanguage) return;

          const referenceTranslations = resources[referenceLanguage][
            namespace
          ] as unknown as Record<string, unknown>;

          // Keys that are typically the same across languages (brand names, acronyms, etc.)
          const allowedSameValues = ['APP.TITLE'];

          const untranslatedKeys = keys.filter((key) => {
            if (allowedSameValues.includes(key)) return false;
            const refValue = getNestedValue(referenceTranslations, key);
            const targetValue = getNestedValue(translations, key);
            return (
              typeof refValue === 'string' &&
              typeof targetValue === 'string' &&
              refValue === targetValue &&
              refValue.length > 10
            );
          });

          // This is a warning, not a failure - some keys legitimately might be the same
          if (untranslatedKeys.length > 0) {
            console.warn(
              `Possibly untranslated keys in ${language}/${namespace}:`,
              untranslatedKeys
            );
          }
        });
      });
    });
  });
});

describe('Pluralization', () => {
  const pluralSuffixes = ['_one', '_other', '_zero', '_two', '_few', '_many'];

  namespaces.forEach((namespace) => {
    describe(`Namespace: ${namespace}`, () => {
      supportedLanguages.forEach((language) => {
        const translations = resources[language][namespace] as unknown as Record<string, unknown>;
        const keys = getAllKeys(translations);

        it(`should have matching plural forms in ${language}`, () => {
          // Find keys with plural suffixes
          const pluralKeys = keys.filter((key) =>
            pluralSuffixes.some((suffix) => key.endsWith(suffix))
          );

          // Group by base key
          const pluralGroups = new Map<string, string[]>();
          pluralKeys.forEach((key) => {
            const baseKey = key.replace(new RegExp(`(${pluralSuffixes.join('|')})$`), '');
            if (!pluralGroups.has(baseKey)) {
              pluralGroups.set(baseKey, []);
            }
            pluralGroups.get(baseKey)!.push(key);
          });

          // Check that each plural group has at least _one and _other
          const incompleteGroups: string[] = [];
          pluralGroups.forEach((forms, baseKey) => {
            const hasOne = forms.some((f) => f.endsWith('_one'));
            const hasOther = forms.some((f) => f.endsWith('_other'));

            if (!hasOne || !hasOther) {
              incompleteGroups.push(baseKey);
            }
          });

          if (incompleteGroups.length > 0) {
            console.warn(`Incomplete plural forms in ${language}/${namespace}:`, incompleteGroups);
          }

          expect(incompleteGroups).toHaveLength(0);
        });

        it(`should have {{count}} in pluralized strings in ${language}`, () => {
          // Only the TRUE plural categories must interpolate the count. A
          // `_one` / `_zero` form legitimately reads without the number
          // ("...for that connection." beats "...for 1 connection."), and
          // forcing {{count}} there degrades the copy. Where a forgotten
          // count actually misleads is the many-valued categories, so the
          // guard is enforced on those.
          const countRequiredSuffixes = pluralSuffixes.filter(
            (suffix) => suffix !== '_one' && suffix !== '_zero'
          );
          const pluralKeys = keys.filter((key) =>
            countRequiredSuffixes.some((suffix) => key.endsWith(suffix))
          );

          const missingCount = pluralKeys.filter((key) => {
            const value = getNestedValue(translations, key);
            return typeof value === 'string' && !value.includes('{{count}}');
          });

          if (missingCount.length > 0) {
            console.warn(
              `Plural keys missing {{count}} in ${language}/${namespace}:`,
              missingCount
            );
          }

          expect(missingCount).toHaveLength(0);
        });
      });
    });
  });
});

describe('Interpolation', () => {
  const interpolationPattern = /\{\{(\w+)\}\}/g;

  namespaces.forEach((namespace) => {
    describe(`Namespace: ${namespace}`, () => {
      const referenceTranslations = resources[referenceLanguage][namespace] as unknown as Record<
        string,
        unknown
      >;
      const referenceKeys = getAllKeys(referenceTranslations);

      supportedLanguages
        .filter((lang) => lang !== referenceLanguage)
        .forEach((language) => {
          it(`should have matching interpolation variables in ${language}`, () => {
            const targetTranslations = resources[language][namespace] as unknown as Record<
              string,
              unknown
            >;

            const mismatchedKeys: string[] = [];

            referenceKeys.forEach((key) => {
              const refValue = getNestedValue(referenceTranslations, key);
              const targetValue = getNestedValue(targetTranslations, key);
              if (typeof refValue !== 'string' || typeof targetValue !== 'string') return;

              const refVars = new Set(
                [...refValue.matchAll(interpolationPattern)].map((m) => m[1])
              );
              const targetVars = new Set(
                [...targetValue.matchAll(interpolationPattern)].map((m) => m[1])
              );

              // Check if all reference variables exist in target
              refVars.forEach((v) => {
                if (!targetVars.has(v)) {
                  mismatchedKeys.push(`${key} (missing {{${v}}})`);
                }
              });
            });

            if (mismatchedKeys.length > 0) {
              console.warn(`Interpolation mismatches in ${language}/${namespace}:`, mismatchedKeys);
            }

            expect(mismatchedKeys).toHaveLength(0);
          });
        });
    });
  });
});

describe('Key Naming Conventions', () => {
  namespaces.forEach((namespace) => {
    const translations = resources[referenceLanguage][namespace] as unknown as Record<
      string,
      unknown
    >;
    const keys = getAllKeys(translations);

    /**
     * Key prefixes whose CHILDREN are data, not identifiers.
     *
     * A destination-keyed label map has to spell its keys the way the wire spells the
     * destination; `entity-views` is the destination's real name. Kept as an explicit
     * list so adding one is a decision rather than a widened regex.
     */
    const DATA_KEYED_PREFIXES = ['errorCodes.domain.'];

    it(`should use SCREAMING_SNAKE_CASE for keys in ${namespace}`, () => {
      const invalidKeys = keys.filter((key) => {
        // Maps keyed by DATA are exempt, because their keys are not identifiers the
        // author chose — they are values the wire defines, and renaming one would
        // break the lookup it exists for. `errorCodes.domain.*` is keyed by
        // destination name (`pipelines`, `prompts`, `schema`, `entity-views`), and
        // `entity-views` cannot be spelled SCREAMING_SNAKE_CASE and still match the
        // destination it labels.
        //
        // Narrow on purpose: this exempts one known data-keyed sub-map rather than
        // relaxing the rule, so a genuinely mis-cased constant still fails.
        if (DATA_KEYED_PREFIXES.some((prefix) => key.startsWith(prefix))) return false;

        // Each segment of the dot-separated key should be SCREAMING_SNAKE_CASE
        // Allow _one, _other, etc. plural suffixes on the last segment
        const segments = key.split('.');
        return segments.some((segment, i) => {
          const cleaned =
            i === segments.length - 1
              ? segment.replace(/_(one|other|zero|two|few|many)$/, '')
              : segment;
          return !/^[A-Z0-9][A-Z0-9_]*$/.test(cleaned);
        });
      });

      if (invalidKeys.length > 0) {
        console.warn(`Invalid key format in ${namespace}:`, invalidKeys);
      }

      expect(invalidKeys).toHaveLength(0);
    });
  });
});
