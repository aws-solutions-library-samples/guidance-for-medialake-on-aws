/**
 * Tests for Config Service API hooks — admin themes & org theme policy.
 *
 * Covers:
 * - tokenOverrides validation (validateTokenOverrides)
 * - Query key factory structure
 * - Hook existence and type correctness
 */

import { describe, it, expect } from 'vitest';
import { validateTokenOverrides, adminThemeKeys, themePolicyKeys } from '../index';

// validateTokenOverrides

describe('validateTokenOverrides', () => {
  it('accepts valid hex colors', () => {
    const result = validateTokenOverrides({
      '--color-primary': '#6366f1',
      '--color-accent': '#f59e0b',
      '--color-bg': '#fff',
      '--color-alpha': '#ff000080',
    });
    expect(result).toEqual([]);
  });

  it('accepts valid rgb/rgba colors', () => {
    const result = validateTokenOverrides({
      '--color-primary': 'rgb(99, 102, 241)',
      '--color-accent': 'rgba(245, 158, 11, 0.5)',
    });
    expect(result).toEqual([]);
  });

  it('accepts valid hsl/hsla colors', () => {
    const result = validateTokenOverrides({
      '--color-primary': 'hsl(239, 84%, 67%)',
      '--color-accent': 'hsla(38, 92%, 50%, 0.8)',
    });
    expect(result).toEqual([]);
  });

  it('accepts valid CSS number strings', () => {
    const result = validateTokenOverrides({
      '--surface-blur': '12px',
      '--surface-saturate': '180%',
      '--noise-opacity': '0.03',
      '--font-weight': '600',
      '--transition': '200ms',
    });
    expect(result).toEqual([]);
  });

  it('accepts named CSS colors', () => {
    const result = validateTokenOverrides({
      '--color-primary': 'red',
      '--color-accent': 'transparent',
    });
    expect(result).toEqual([]);
  });

  it('rejects invalid values and returns their keys', () => {
    const result = validateTokenOverrides({
      '--color-primary': '#6366f1',
      '--bad-value': 'not a color or number!',
      '--another-bad': 'url(something)',
      '--surface-blur': '12px',
    });
    expect(result).toEqual(['--bad-value', '--another-bad']);
  });

  it('returns empty array for empty overrides', () => {
    expect(validateTokenOverrides({})).toEqual([]);
  });
});

// Query Keys

describe('adminThemeKeys', () => {
  it('produces correct root key', () => {
    expect(adminThemeKeys.all).toEqual(['admin-themes']);
  });

  it('produces correct list keys', () => {
    expect(adminThemeKeys.lists()).toEqual(['admin-themes', 'list']);
  });

  it('produces correct filtered list keys', () => {
    const filters = { isPublished: true };
    expect(adminThemeKeys.list(filters)).toEqual(['admin-themes', 'list', { isPublished: true }]);
  });

  it('produces correct detail keys', () => {
    expect(adminThemeKeys.detail('theme-123')).toEqual(['admin-themes', 'detail', 'theme-123']);
  });
});

describe('themePolicyKeys', () => {
  it('produces correct root key', () => {
    expect(themePolicyKeys.all).toEqual(['theme-policy']);
  });

  it('produces correct detail key', () => {
    expect(themePolicyKeys.detail()).toEqual(['theme-policy', 'detail']);
  });
});
