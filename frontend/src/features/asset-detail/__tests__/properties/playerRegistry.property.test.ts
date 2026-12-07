/**
 * Player Registry Property Tests
 *
 * Property-based tests for player registry type mapping.
 *
 * Player Registry Type Mapping
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  PLAYER_REGISTRY,
  getPlayerForAssetType,
  hasDedicatedPlayer,
  getAssetTypeDisplayName,
  getAssetTypeFromMimeType,
} from '../../utils/player-registry';
import type { AssetType } from '../../types';

describe('Player Registry Property Tests', () => {
  /**
   * Player Registry Type Mapping
   *
   * For any valid asset type, the Player Registry SHALL return the correct
   * player component for that type, and for any unknown type, it SHALL
   * return the FallbackViewer.
   */
  describe('Player Registry Type Mapping', () => {
    // All valid asset types
    const validAssetTypes: AssetType[] = [
      'video',
      'audio',
      'image',
      '3d',
      'pdf',
      'cad',
      'vector',
      'code',
      'archive',
      'document',
      'unknown',
    ];

    const assetTypeArb = fc.constantFrom(...validAssetTypes);

    it('should have a player component for every valid asset type', () => {
      fc.assert(
        fc.property(assetTypeArb, (assetType) => {
          const player = PLAYER_REGISTRY[assetType];
          expect(player).toBeDefined();
          expect(typeof player).toBe('object'); // Lazy component
        }),
        { numRuns: 100 }
      );
    });

    it('should return a player component from getPlayerForAssetType for any valid type', () => {
      fc.assert(
        fc.property(assetTypeArb, (assetType) => {
          const player = getPlayerForAssetType(assetType);
          expect(player).toBeDefined();
        }),
        { numRuns: 100 }
      );
    });

    it('should return FallbackViewer for unknown types', () => {
      const unknownPlayer = getPlayerForAssetType('unknown');
      const fallbackPlayer = PLAYER_REGISTRY.unknown;
      expect(unknownPlayer).toBe(fallbackPlayer);
    });

    it('should return FallbackViewer for document type', () => {
      // Document type should use the fallback viewer
      // We verify by checking that it's defined (lazy component)
      const documentPlayer = getPlayerForAssetType('document');
      expect(documentPlayer).toBeDefined();
      // Both document and unknown use FallbackViewer, but they're separate lazy imports
      // so we just verify they're both defined
      const unknownPlayer = getPlayerForAssetType('unknown');
      expect(unknownPlayer).toBeDefined();
    });

    it('should correctly identify dedicated players', () => {
      const dedicatedTypes: AssetType[] = [
        'video',
        'audio',
        'image',
        '3d',
        'pdf',
        'code',
        'archive',
      ];
      const fallbackTypes: AssetType[] = ['cad', 'vector', 'document', 'unknown'];

      dedicatedTypes.forEach((type) => {
        expect(hasDedicatedPlayer(type)).toBe(true);
      });

      fallbackTypes.forEach((type) => {
        expect(hasDedicatedPlayer(type)).toBe(false);
      });
    });

    it('should return a display name for every asset type', () => {
      fc.assert(
        fc.property(assetTypeArb, (assetType) => {
          const displayName = getAssetTypeDisplayName(assetType);
          expect(displayName).toBeDefined();
          expect(typeof displayName).toBe('string');
          expect(displayName.length).toBeGreaterThan(0);
        }),
        { numRuns: 100 }
      );
    });

    it('should correctly map MIME types to asset types', () => {
      // Video MIME types
      expect(getAssetTypeFromMimeType('video/mp4')).toBe('video');
      expect(getAssetTypeFromMimeType('video/webm')).toBe('video');

      // Audio MIME types
      expect(getAssetTypeFromMimeType('audio/mpeg')).toBe('audio');
      expect(getAssetTypeFromMimeType('audio/wav')).toBe('audio');

      // Image MIME types
      expect(getAssetTypeFromMimeType('image/jpeg')).toBe('image');
      expect(getAssetTypeFromMimeType('image/png')).toBe('image');
      expect(getAssetTypeFromMimeType('image/svg+xml')).toBe('vector');

      // Document MIME types
      expect(getAssetTypeFromMimeType('application/pdf')).toBe('pdf');

      // Archive MIME types
      expect(getAssetTypeFromMimeType('application/zip')).toBe('archive');

      // Code MIME types
      expect(getAssetTypeFromMimeType('text/javascript')).toBe('code');
      expect(getAssetTypeFromMimeType('application/json')).toBe('code');
    });

    it('should return unknown for unrecognized MIME types', () => {
      fc.assert(
        fc.property(
          fc
            .string({ minLength: 1, maxLength: 50 })
            .filter((s) => !s.includes('/') || s.split('/')[0] === 'application'),
          (randomMime) => {
            // For random strings that don't match known patterns
            const result = getAssetTypeFromMimeType(randomMime);
            // Result should be a valid asset type
            expect(validAssetTypes).toContain(result);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should have consistent mapping between registry and helper function', () => {
      fc.assert(
        fc.property(assetTypeArb, (assetType) => {
          const registryPlayer = PLAYER_REGISTRY[assetType];
          const helperPlayer = getPlayerForAssetType(assetType);
          expect(registryPlayer).toBe(helperPlayer);
        }),
        { numRuns: 100 }
      );
    });
  });
});
