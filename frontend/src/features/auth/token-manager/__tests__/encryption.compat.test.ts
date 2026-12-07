import { describe, expect, it } from 'vitest';
import CryptoJS from 'crypto-js';
import { encrypt, decrypt } from '@/features/auth/token-manager/encryption';
describe('encryption compat with the full crypto-js API', () => {
  it('decrypts ciphertext produced by the full library with explicit CBC/Pkcs7', () => {
    const key = 'k-123';
    const legacy = CryptoJS.AES.encrypt('hello tokens', key, {
      mode: CryptoJS.mode.CBC,
      padding: CryptoJS.pad.Pkcs7,
    }).toString();
    expect(decrypt(legacy, key)).toBe('hello tokens');
  });
  it('produces ciphertext the full library decrypts', () => {
    const key = 'k-456';
    const mine = encrypt('round trip', key);
    expect(
      CryptoJS.AES.decrypt(mine, key, {
        mode: CryptoJS.mode.CBC,
        padding: CryptoJS.pad.Pkcs7,
      }).toString(CryptoJS.enc.Utf8)
    ).toBe('round trip');
  });
});
