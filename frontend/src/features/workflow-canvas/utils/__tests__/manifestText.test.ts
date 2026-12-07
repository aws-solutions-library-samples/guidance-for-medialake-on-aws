/**
 * Regression tests for manifest-text translation safety.
 *
 * Node manifests ship literal English copy. Passing it through i18next's `t()`
 * truncated it at the first colon, because `nsSeparator` defaults to `':'` and
 * the app only overrides `keySeparator`. These tests pin the boundary: real keys
 * still translate, literal copy is returned verbatim.
 */

import { describe, it, expect, vi } from 'vitest';
import { looksLikeI18nKey, manifestAwareT } from '../manifestText';

/** Stand-in for i18next `t`: mimics "return the post-colon remainder on a miss". */
function fakeT(catalogue: Record<string, string> = {}) {
  return vi.fn((key: string) => {
    if (key in catalogue) return catalogue[key];
    const colon = key.indexOf(':');
    return colon === -1 ? key : key.slice(colon + 1);
  });
}

describe('looksLikeI18nKey', () => {
  it.each([
    'FORM.SELECT_PARENT_FIRST',
    'CANVAS.FACE_PARAM_EMPTY',
    'NODES.PRESIGN_URL.FIELDS.PURPOSE',
    'TITLE',
  ])('treats %s as a key', (value) => {
    expect(looksLikeI18nKey(value)).toBe(true);
  });

  it.each([
    'Expires In (seconds)',
    'Audio or video',
    's3://bucket/tenants/t-1/derived/asset/proxy.mp3',
    'Explicit s3:// URI to sign, bypassing representation resolution entirely.',
    'Viewing / listening proxy (audio + video)',
    'Require Media Kind',
  ])('treats %s as display copy', (value) => {
    expect(looksLikeI18nKey(value)).toBe(false);
  });
});

describe('manifestAwareT', () => {
  it('still translates real i18n keys', () => {
    const t = fakeT({ 'FORM.SELECT_PARENT_FIRST': 'Select a parent first' });
    expect(manifestAwareT(t)('FORM.SELECT_PARENT_FIRST')).toBe('Select a parent first');
    expect(t).toHaveBeenCalledWith('FORM.SELECT_PARENT_FIRST', undefined);
  });

  it('forwards interpolation options for real keys', () => {
    const t = fakeT({ 'CANVAS.FACE_PARAM_EDIT': 'Edit' });
    manifestAwareT(t)('CANVAS.FACE_PARAM_EDIT', { label: 'Asset ID' });
    expect(t).toHaveBeenCalledWith('CANVAS.FACE_PARAM_EDIT', { label: 'Asset ID' });
  });

  it('never calls t for literal manifest copy', () => {
    const t = fakeT();
    manifestAwareT(t)('Expires In (seconds)');
    expect(t).not.toHaveBeenCalled();
  });

  // The three strings this bug actually corrupted in the presign-url node.
  it('preserves an s3:// placeholder verbatim', () => {
    const raw = 's3://bucket/tenants/t-1/derived/asset/proxy.mp3';
    expect(fakeT()(raw)).toBe('//bucket/tenants/t-1/derived/asset/proxy.mp3'); // the bug
    expect(manifestAwareT(fakeT())(raw)).toBe(raw); // the fix
  });

  it('preserves a description whose first sentence contains a colon', () => {
    const raw = 'Explicit s3:// URI to sign, bypassing representation resolution entirely.';
    expect(fakeT()(raw)).toBe('// URI to sign, bypassing representation resolution entirely.');
    expect(manifestAwareT(fakeT())(raw)).toBe(raw);
  });

  it('preserves a mid-sentence colon instead of dropping everything before it', () => {
    const raw =
      'Further purposes that are acceptable. Selection order does not matter: the node tries them most-derived first.';
    expect(fakeT()(raw)).toBe(' the node tries them most-derived first.');
    expect(manifestAwareT(fakeT())(raw)).toBe(raw);
  });

  it('passes through empty and non-string values unchanged', () => {
    const t = fakeT();
    expect(manifestAwareT(t)('')).toBe('');
    expect(t).not.toHaveBeenCalled();
  });
});
