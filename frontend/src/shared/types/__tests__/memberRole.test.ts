import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/settings.json';
import fr from '@/i18n/locales/fr/settings.json';
import { MEMBER_ROLES, memberRoleLabelKey } from '../memberRole';

describe('member roles', () => {
  it('offers every backend role, including none (teams only)', () => {
    expect([...MEMBER_ROLES].sort()).toEqual(['admin', 'editor', 'none', 'viewer']);
  });

  it('has an English and French label for every role', () => {
    for (const role of MEMBER_ROLES) {
      const key = memberRoleLabelKey(role).split('.')[1];
      expect((en.TENANTS as Record<string, unknown>)[key]).toBeTruthy();
      expect((fr.TENANTS as Record<string, unknown>)[key]).toBeTruthy();
    }
  });
});
