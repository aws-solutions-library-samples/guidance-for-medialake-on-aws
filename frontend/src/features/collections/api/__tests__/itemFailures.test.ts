import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/collections.json';
import fr from '@/i18n/locales/fr/collections.json';
import type { ItemWriteResult } from '../../types';
import { addFailureReasonKeys } from '../itemFailures';

const failed = (code: string): ItemWriteResult => ({
  refKey: 'ASSET#a',
  status: 'failed',
  transition: 'none',
  error: { code, message: 'x' },
});

describe('addFailureReasonKeys', () => {
  it('gives one key per kind of failure, in order, and ignores entries that did not fail', () => {
    const results: ItemWriteResult[] = [
      failed('REF_NOT_FOUND'),
      { refKey: 'ASSET#b', status: 'added', transition: 'added' },
      failed('REF_NOT_FOUND'),
      failed('REF_CHECK_UNAVAILABLE'),
    ];
    expect(addFailureReasonKeys(results)).toEqual([
      'collections:ITEMS.FAILURE.REF_NOT_FOUND',
      'collections:ITEMS.FAILURE.REF_CHECK_UNAVAILABLE',
    ]);
  });

  it('uses a generic reason for a code it does not know', () => {
    expect(addFailureReasonKeys([failed('SOMETHING_NEW')])).toEqual([
      'collections:ITEMS.FAILURE.OTHER',
    ]);
  });

  it('has a reason in English and French for every key it can return', () => {
    const codes = ['REF_NOT_FOUND', 'REF_CHECK_UNAVAILABLE', 'INVALID_REF', 'OTHER'];
    for (const code of codes) {
      expect((en.ITEMS.FAILURE as Record<string, string>)[code]).toBeTruthy();
      expect((fr.ITEMS.FAILURE as Record<string, string>)[code]).toBeTruthy();
    }
  });
});
