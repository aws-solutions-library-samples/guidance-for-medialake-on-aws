/**
 * previewAliasId mirrors the server's slug rule so the preview a person sees in
 * the dialog is the id the server will mint (absent a collision suffix).
 */
import { describe, it, expect } from 'vitest';
import { previewAliasId } from '../utils/stableId';

describe('previewAliasId', () => {
  it('matches the server rule on representative names', () => {
    expect(previewAliasId('Fast Chat')).toBe('fast-chat');
    expect(previewAliasId('Claude 3.5 Sonnet (default)')).toBe('claude-3-5-sonnet-default');
    expect(previewAliasId('  --Vision__Router!!  ')).toBe('vision-router');
  });

  it('never yields an empty or over-long id', () => {
    expect(previewAliasId('★★★')).toBe('alias');
    expect(previewAliasId('x'.repeat(300))).toHaveLength(64);
    expect(previewAliasId('x'.repeat(300))).toMatch(/^[a-z0-9-]{1,64}$/);
  });
});
