/**
 * TokenManager - Provider-agnostic token lifecycle management
 *
 * Handles token storage, expiration tracking, refresh coordination,
 * and OAuth state management.
 */

import type { AuthTokens } from '../types';

/**
 * Storage strategy options for tokens
 */
export type TokenStorageType = 'memory' | 'localStorage' | 'sessionStorage';

/**
 * Configuration options for TokenManager
 */
export interface TokenManagerConfig {
  /** Seconds before expiry to trigger refresh (default: 300 = 5 min) */
  refreshThresholdSeconds?: number;
  /** Storage key for persisted tokens */
  storageKey?: string;
  /** Storage strategy */
  storage: TokenStorageType;
  /** Encryption key (required for localStorage) */
  encryptionKey?: string;
}

/**
 * Internal structure for stored token data
 */
interface StoredTokenData {
  tokens: AuthTokens;
  storedAt: number;
}

/**
 * OAuth state entry with expiration
 */
interface OAuthStateEntry {
  value: string;
  expiresAt: number;
  codeVerifier?: string;
}

/** Default refresh threshold in seconds (5 minutes) */
const DEFAULT_REFRESH_THRESHOLD = 300;

/** Default storage key */
const DEFAULT_STORAGE_KEY = 'auth_tokens';

/** OAuth state TTL in milliseconds (10 minutes) */
const OAUTH_STATE_TTL_MS = 10 * 60 * 1000;

/**
 * TokenManager class for managing authentication tokens
 *
 * Features:
 * - Multiple storage strategies (memory, sessionStorage, localStorage)
 * - AES-256 encryption for localStorage
 * - Expiry tracking with configurable threshold
 * - Refresh coordination with promise deduplication
 * - OAuth state management with TTL
 */
export class TokenManager {
  private tokens: AuthTokens | null = null;
  private refreshPromise: Promise<AuthTokens> | null = null;
  private stateStore: Map<string, OAuthStateEntry> = new Map();
  private config: Required<Omit<TokenManagerConfig, 'encryptionKey'>> & {
    encryptionKey?: string;
  };

  // Encryption functions - will be set by encryption module
  private encryptFn?: (data: string, key: string) => string;
  private decryptFn?: (data: string, key: string) => string;

  constructor(config: TokenManagerConfig) {
    this.config = {
      refreshThresholdSeconds: config.refreshThresholdSeconds ?? DEFAULT_REFRESH_THRESHOLD,
      storageKey: config.storageKey ?? DEFAULT_STORAGE_KEY,
      storage: config.storage,
      encryptionKey: config.encryptionKey,
    };

    // Validate localStorage requires encryption key
    if (this.config.storage === 'localStorage' && !this.config.encryptionKey) {
      throw new Error('Encryption key is required for localStorage storage');
    }
  }

  /**
   * Set encryption functions (called by encryption module)
   */
  setEncryptionFunctions(
    encrypt: (data: string, key: string) => string,
    decrypt: (data: string, key: string) => string
  ): void {
    this.encryptFn = encrypt;
    this.decryptFn = decrypt;
  }

  // Token Operations

  /**
   * Store tokens in the configured storage
   */
  setTokens(tokens: AuthTokens): void {
    this.tokens = tokens;
    this.persistTokens(tokens);
  }

  /**
   * Get current tokens from memory or storage
   */
  getTokens(): AuthTokens | null {
    if (this.tokens) {
      return this.tokens;
    }

    // Try to load from storage
    const stored = this.loadTokens();
    if (stored) {
      this.tokens = stored;
    }
    return this.tokens;
  }

  /**
   * Get the current access token
   */
  getAccessToken(): string | null {
    const tokens = this.getTokens();
    return tokens?.accessToken ?? null;
  }

  /**
   * Clear all stored tokens
   */
  clear(): void {
    this.tokens = null;
    this.clearStorage();
  }

  // Expiry Tracking

  /**
   * Check if tokens are expired or within the refresh threshold
   */
  isExpiredOrNearExpiry(): boolean {
    const tokens = this.getTokens();
    if (!tokens) {
      return true;
    }

    const timeUntilExpiry = this.getTimeUntilExpiry();
    return timeUntilExpiry <= this.config.refreshThresholdSeconds;
  }

  /**
   * Check if tokens are fully expired
   */
  isExpired(): boolean {
    const tokens = this.getTokens();
    if (!tokens) {
      return true;
    }

    return this.getTimeUntilExpiry() <= 0;
  }

  /**
   * Get seconds until token expiry
   */
  getTimeUntilExpiry(): number {
    const tokens = this.getTokens();
    if (!tokens) {
      return 0;
    }

    const expiresAt = tokens.issuedAt + tokens.expiresIn;
    const now = Math.floor(Date.now() / 1000);
    return Math.max(0, expiresAt - now);
  }

  // Refresh Coordination

  /**
   * Coordinate token refresh to prevent concurrent refresh operations
   *
   * If a refresh is already in progress, returns the existing promise.
   * Otherwise, executes the refresh function and caches the promise.
   *
   * @param refreshFn - Function that performs the actual token refresh
   * @returns Promise resolving to new tokens
   */
  async coordinateRefresh(refreshFn: () => Promise<AuthTokens>): Promise<AuthTokens> {
    // If refresh is already in progress, return existing promise
    if (this.refreshPromise) {
      return this.refreshPromise;
    }

    // Start new refresh operation
    this.refreshPromise = refreshFn()
      .then((tokens) => {
        this.setTokens(tokens);
        return tokens;
      })
      .finally(() => {
        this.refreshPromise = null;
      });

    return this.refreshPromise;
  }

  // OAuth State Management

  /**
   * Generate a cryptographically secure state parameter
   */
  generateState(): string {
    const array = new Uint8Array(32);
    crypto.getRandomValues(array);
    return Array.from(array, (byte) => byte.toString(16).padStart(2, '0')).join('');
  }

  /**
   * Store OAuth state with TTL
   *
   * @param state - The state parameter to store
   * @param ttlMs - Time-to-live in milliseconds (default: 10 minutes)
   * @param codeVerifier - Optional PKCE code verifier
   */
  storeState(state: string, ttlMs: number = OAUTH_STATE_TTL_MS, codeVerifier?: string): void {
    const expiresAt = Date.now() + ttlMs;
    this.stateStore.set(state, { value: state, expiresAt, codeVerifier });

    // Clean up expired states
    this.cleanupExpiredStates();
  }

  /**
   * Validate and consume OAuth state
   *
   * @param state - The state parameter to validate
   * @returns true if valid (and removes it), false if invalid or expired
   */
  validateState(state: string): boolean {
    const entry = this.stateStore.get(state);

    if (!entry) {
      return false;
    }

    // Check if expired
    if (Date.now() > entry.expiresAt) {
      this.stateStore.delete(state);
      return false;
    }

    // Valid - remove and return true (one-time use)
    this.stateStore.delete(state);
    return true;
  }

  /**
   * Get the code verifier for a state (for PKCE)
   */
  getCodeVerifier(state: string): string | undefined {
    return this.stateStore.get(state)?.codeVerifier;
  }

  // Serialization

  /**
   * Serialize tokens to JSON string
   */
  serialize(): string {
    const tokens = this.getTokens();
    if (!tokens) {
      return JSON.stringify(null);
    }
    return JSON.stringify(tokens);
  }

  /**
   * Deserialize tokens from JSON string and create a new TokenManager
   */
  static deserialize(json: string, config: TokenManagerConfig): TokenManager {
    const manager = new TokenManager(config);
    const tokens = JSON.parse(json) as AuthTokens | null;
    if (tokens) {
      manager.tokens = tokens;
    }
    return manager;
  }

  // Private Methods

  private persistTokens(tokens: AuthTokens): void {
    if (this.config.storage === 'memory') {
      return;
    }

    const data: StoredTokenData = {
      tokens,
      storedAt: Date.now(),
    };

    const jsonData = JSON.stringify(data);
    let storageValue: string;

    if (this.config.storage === 'localStorage' && this.config.encryptionKey) {
      if (!this.encryptFn) {
        throw new Error('Encryption function not set. Call setEncryptionFunctions first.');
      }
      storageValue = this.encryptFn(jsonData, this.config.encryptionKey);
    } else {
      storageValue = jsonData;
    }

    const storage = this.getStorage();
    if (storage) {
      storage.setItem(this.config.storageKey, storageValue);
    }
  }

  private loadTokens(): AuthTokens | null {
    if (this.config.storage === 'memory') {
      return null;
    }

    const storage = this.getStorage();
    if (!storage) {
      return null;
    }

    const storageValue = storage.getItem(this.config.storageKey);
    if (!storageValue) {
      return null;
    }

    try {
      let jsonData: string;

      if (this.config.storage === 'localStorage' && this.config.encryptionKey) {
        if (!this.decryptFn) {
          throw new Error('Decryption function not set. Call setEncryptionFunctions first.');
        }
        jsonData = this.decryptFn(storageValue, this.config.encryptionKey);
      } else {
        jsonData = storageValue;
      }

      const data = JSON.parse(jsonData) as StoredTokenData;
      return data.tokens;
    } catch {
      // Invalid data, clear it
      this.clearStorage();
      return null;
    }
  }

  private clearStorage(): void {
    if (this.config.storage === 'memory') {
      return;
    }

    const storage = this.getStorage();
    if (storage) {
      storage.removeItem(this.config.storageKey);
    }
  }

  private getStorage(): Storage | null {
    if (typeof window === 'undefined') {
      return null;
    }

    switch (this.config.storage) {
      case 'localStorage':
        return window.localStorage;
      case 'sessionStorage':
        return window.sessionStorage;
      default:
        return null;
    }
  }

  private cleanupExpiredStates(): void {
    const now = Date.now();
    for (const [key, entry] of this.stateStore.entries()) {
      if (now > entry.expiresAt) {
        this.stateStore.delete(key);
      }
    }
  }
}
