/**
 * Right-panel tab domain — Unit Tests
 *
 * Verifies the tab-id guard, normalizer (legacy-IA migration onto the locked
 * axis), and default.
 */

import { describe, it, expect } from 'vitest';
import {
  RIGHT_PANEL_TAB_IDS,
  DEFAULT_RIGHT_PANEL_TAB,
  SEGMENT_CAPABLE_ASSET_TYPES,
  isRightPanelTabId,
  normalizeRightPanelTab,
  rightPanelTabIdsFor,
  supportsSegmentMetadata,
} from '../constants';
import type { AssetType } from '../types';

describe('right-panel tab domain', () => {
  it('exposes the four locked-axis tab ids in order', () => {
    expect(RIGHT_PANEL_TAB_IDS).toEqual([
      'asset-metadata',
      'entities',
      'segment-metadata',
      'comments-reviews',
    ]);
  });

  it('defaults to asset-metadata', () => {
    expect(DEFAULT_RIGHT_PANEL_TAB).toBe('asset-metadata');
  });

  describe('isRightPanelTabId', () => {
    it('accepts valid ids', () => {
      expect(isRightPanelTabId('asset-metadata')).toBe(true);
      expect(isRightPanelTabId('entities')).toBe(true);
      expect(isRightPanelTabId('segment-metadata')).toBe(true);
      expect(isRightPanelTabId('comments-reviews')).toBe(true);
    });

    it('rejects invalid values', () => {
      expect(isRightPanelTabId('details')).toBe(false); // legacy IA
      expect(isRightPanelTabId('technical')).toBe(false); // retired
      expect(isRightPanelTabId('pipelines')).toBe(false); // moved to the left rail
      expect(isRightPanelTabId('')).toBe(false);
      expect(isRightPanelTabId(undefined)).toBe(false);
      expect(isRightPanelTabId(null)).toBe(false);
      expect(isRightPanelTabId(42)).toBe(false);
    });
  });

  describe('normalizeRightPanelTab', () => {
    it('returns valid ids unchanged', () => {
      expect(normalizeRightPanelTab('entities')).toBe('entities');
      expect(normalizeRightPanelTab('comments-reviews')).toBe('comments-reviews');
    });

    it('migrates legacy-IA values onto the locked axis', () => {
      expect(normalizeRightPanelTab('details')).toBe('asset-metadata');
      expect(normalizeRightPanelTab('ai')).toBe('asset-metadata');
      expect(normalizeRightPanelTab('technical')).toBe('asset-metadata');
      expect(normalizeRightPanelTab('transcript')).toBe('segment-metadata');
      // pipelines moved to the LEFT rail — falls back to the default here.
      expect(normalizeRightPanelTab('pipelines')).toBe('asset-metadata');
    });

    it('falls back to the default for stale / invalid values', () => {
      expect(normalizeRightPanelTab('markers')).toBe('asset-metadata');
      expect(normalizeRightPanelTab('chat')).toBe('asset-metadata');
      expect(normalizeRightPanelTab(undefined)).toBe('asset-metadata');
      expect(normalizeRightPanelTab(null)).toBe('asset-metadata');
      expect(normalizeRightPanelTab(123)).toBe('asset-metadata');
    });

    it('clamps segment-metadata to the default for non-timed asset types', () => {
      expect(normalizeRightPanelTab('segment-metadata', 'image')).toBe('asset-metadata');
      expect(normalizeRightPanelTab('segment-metadata', 'pdf')).toBe('asset-metadata');
      expect(normalizeRightPanelTab('segment-metadata', '3d')).toBe('asset-metadata');
      // Legacy transcript migration lands on segment-metadata — clamp that too.
      expect(normalizeRightPanelTab('transcript', 'document')).toBe('asset-metadata');
    });

    it('keeps segment-metadata for timed media', () => {
      expect(normalizeRightPanelTab('segment-metadata', 'video')).toBe('segment-metadata');
      expect(normalizeRightPanelTab('segment-metadata', 'audio')).toBe('segment-metadata');
      expect(normalizeRightPanelTab('transcript', 'video')).toBe('segment-metadata');
    });

    it('leaves non-segment tabs untouched regardless of asset type', () => {
      expect(normalizeRightPanelTab('entities', 'image')).toBe('entities');
      expect(normalizeRightPanelTab('comments-reviews', 'archive')).toBe('comments-reviews');
    });
  });
});

describe('segment capability (timed media only)', () => {
  const NON_TIMED: AssetType[] = [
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

  it('segments apply to video and audio only — strict allowlist', () => {
    expect(SEGMENT_CAPABLE_ASSET_TYPES).toEqual(['video', 'audio']);
    expect(supportsSegmentMetadata('video')).toBe(true);
    expect(supportsSegmentMetadata('audio')).toBe(true);
    for (const type of NON_TIMED) {
      expect(supportsSegmentMetadata(type), type).toBe(false);
    }
  });

  it('rightPanelTabIdsFor keeps the full locked axis for timed media', () => {
    expect(rightPanelTabIdsFor('video')).toEqual(RIGHT_PANEL_TAB_IDS);
    expect(rightPanelTabIdsFor('audio')).toEqual(RIGHT_PANEL_TAB_IDS);
  });

  it('rightPanelTabIdsFor drops only segment-metadata for non-timed types (order preserved)', () => {
    for (const type of NON_TIMED) {
      expect(rightPanelTabIdsFor(type), type).toEqual([
        'asset-metadata',
        'entities',
        'comments-reviews',
      ]);
    }
  });
});
