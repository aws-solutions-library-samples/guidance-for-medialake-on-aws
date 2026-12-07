/**
 * Token Encryption Module
 *
 * Provides AES-256 encryption for secure token storage in localStorage.
 */

// Submodules, not the `crypto-js` root: the root pulls every cipher and hash
// (SHA-3, RIPEMD, Rabbit, ...) into the entry chunk, and the shell only needs
// AES. `crypto-js/aes` defaults to CBC + Pkcs7, exactly what was passed
// explicitly before, so existing tokens in localStorage keep decrypting
// (locked by encryption.compat.test.ts against the full library).
import AES from 'crypto-js/aes';
import Utf8 from 'crypto-js/enc-utf8';

/**
 * Encrypt data using AES-256
 *
 * @param data - Plain text data to encrypt
 * @param key - Encryption key
 * @returns Encrypted string (Base64 encoded)
 */
export function encrypt(data: string, key: string): string {
  const encrypted = AES.encrypt(data, key);
  return encrypted.toString();
}

/**
 * Decrypt data using AES-256
 *
 * @param encryptedData - Encrypted string (Base64 encoded)
 * @param key - Encryption key
 * @returns Decrypted plain text
 * @throws Error if decryption fails
 */
export function decrypt(encryptedData: string, key: string): string {
  const decrypted = AES.decrypt(encryptedData, key);

  const result = decrypted.toString(Utf8);

  if (!result) {
    throw new Error('Decryption failed: invalid key or corrupted data');
  }

  return result;
}

/**
 * Check if a string appears to be encrypted (not valid JSON)
 *
 * @param data - String to check
 * @returns true if the data appears to be encrypted
 */
export function isEncrypted(data: string): boolean {
  try {
    JSON.parse(data);
    return false; // Valid JSON = not encrypted
  } catch {
    return true; // Not valid JSON = likely encrypted
  }
}

/**
 * Create a TokenManager with encryption functions pre-configured
 */
export function createEncryptedTokenManager(
  TokenManagerClass: typeof import('./TokenManager').TokenManager,
  config: import('./TokenManager').TokenManagerConfig
): import('./TokenManager').TokenManager {
  const manager = new TokenManagerClass(config);
  manager.setEncryptionFunctions(encrypt, decrypt);
  return manager;
}
