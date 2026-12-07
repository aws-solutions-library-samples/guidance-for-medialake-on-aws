/**
 * Viewer registry tests.
 *
 * Proves: (1) asset type classification maps to the right viewer kind; (2) each
 * kind resolves to a lazy component (code-split); (3) the resolver never throws
 * and falls back to `document` for unknown types — so the shell can resolve a
 * viewer for ANY asset without type-branching.
 */

import { describe, it, expect } from 'vitest';
import { classifyAssetType, resolveViewer, VIEWER_REGISTRY } from '../registry';

describe('viewer registry — classifyAssetType', () => {
  it.each([
    ['video/mp4', 'video'],
    ['video', 'video'],
    ['image/png', 'image'],
    ['image', 'image'],
    ['audio/wav', 'audio'],
    ['audio', 'audio'],
    ['application/pdf', 'document'],
    ['text/plain', 'document'],
    ['document', 'document'],
  ] as const)('classifies %s → %s', (input, expected) => {
    expect(classifyAssetType(input)).toBe(expected);
  });

  it('falls back to document for unknown / empty types', () => {
    expect(classifyAssetType(undefined)).toBe('document');
    expect(classifyAssetType(null)).toBe('document');
    expect(classifyAssetType('weird/thing')).toBe('document');
  });

  // A pipeline-opened review (human-review node) carries no asset type. Classifying it as
  // `document` mounted the PDF viewer over an image's webp proxy ("Failed to load PDF file").
  it.each([
    ['webp', 'image'],
    ['JPG', 'image'],
    ['mp4', 'video'],
    ['m3u8', 'video'],
    ['wav', 'audio'],
    ['pdf', 'document'],
  ] as const)('with no type, the proxy format %s decides → %s', (format, expected) => {
    expect(classifyAssetType(undefined, format)).toBe(expected);
    expect(classifyAssetType(null, format)).toBe(expected);
    expect(classifyAssetType('', format)).toBe(expected);
  });

  it('an explicit type wins over the proxy format', () => {
    // A document's viewing proxy may be a rendered webp page; it is still a document.
    expect(classifyAssetType('document', 'webp')).toBe('document');
    expect(classifyAssetType('video/mp4', 'webp')).toBe('video');
  });

  it('falls back to document when neither type nor format names a kind', () => {
    expect(classifyAssetType(undefined, 'xyz')).toBe('document');
    expect(classifyAssetType(undefined, '')).toBe('document');
  });
});

describe('viewer registry — lazy resolution', () => {
  it('exposes a lazy component for every kind', () => {
    for (const kind of ['video', 'image', 'audio', 'document'] as const) {
      const Comp = VIEWER_REGISTRY[kind];
      // React.lazy components carry a `$$typeof` lazy marker and are objects.
      expect(Comp).toBeTypeOf('object');
      expect((Comp as { $$typeof?: symbol }).$$typeof).toBeDefined();
    }
  });

  it('resolveViewer returns the same lazy component as the registry entry', () => {
    expect(resolveViewer('video/mp4')).toBe(VIEWER_REGISTRY.video);
    expect(resolveViewer('image/jpeg')).toBe(VIEWER_REGISTRY.image);
    expect(resolveViewer('audio/mpeg')).toBe(VIEWER_REGISTRY.audio);
    expect(resolveViewer('application/pdf')).toBe(VIEWER_REGISTRY.document);
    expect(resolveViewer('anything-else')).toBe(VIEWER_REGISTRY.document);
    expect(resolveViewer(undefined, 'webp')).toBe(VIEWER_REGISTRY.image);
  });
});
