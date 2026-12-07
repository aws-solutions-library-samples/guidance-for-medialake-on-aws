/**
 * Facet label resolution.
 *
 * The property that matters: a facet heading must be localizable. Headings used to
 * render the backend's `label` directly — the binding's logical name, stored once per
 * tenant in whatever language the author typed — so the French UI showed English facet
 * names with no way to translate them.
 */

import { describe, it, expect, vi } from 'vitest';
import { facetLabel, facetLabelKey, facetValueLabel, fieldLabel } from '../components/facet-labels';

/** Stands in for i18next: returns a translation when one exists, else the fallback. */
function translator(catalog: Record<string, string>) {
  return vi.fn(
    (key: string, options: { defaultValue: string }) => catalog[key] ?? options.defaultValue
  );
}

describe('fieldLabel', () => {
  it('humanizes a snake_case field id', () => {
    expect(fieldLabel('asset_type')).toBe('Asset type');
  });

  it('humanizes a camelCase field id', () => {
    expect(fieldLabel('documentKind')).toBe('Document Kind');
  });
});

describe('facetLabelKey', () => {
  it('resolves snake_case and camelCase to the SAME key', () => {
    // The backend sends both spellings for this facet; one logical facet must not
    // need two translation entries.
    expect(facetLabelKey('document_kind')).toBe('search:FACETS.DOCUMENT_KIND');
    expect(facetLabelKey('documentKind')).toBe('search:FACETS.DOCUMENT_KIND');
  });

  it('namespaces the key so it cannot collide with other search strings', () => {
    expect(facetLabelKey('tags')).toBe('search:FACETS.TAGS');
  });

  it('flattens the dots in a dotted field id into ONE key segment', () => {
    // i18next runs with `keySeparator: '.'`, so leaving the dot in place asked for the
    // nested path FACETS -> CONTENT -> DOCUMENT_KIND. No locale file has that shape, so
    // every dotted facet missed its translation and fell through to the backend's
    // English label — which is what kept the French search rail in English even after
    // translation-by-field-id landed.
    expect(facetLabelKey('content.documentKind')).toBe('search:FACETS.CONTENT_DOCUMENT_KIND');
    expect(facetLabelKey('asset.assetType')).toBe('search:FACETS.ASSET_ASSET_TYPE');
    expect(facetLabelKey('segment.namespace')).toBe('search:FACETS.SEGMENT_NAMESPACE');
  });

  it('keys a minted field id on the WHOLE id, so per-namespace facets stay distinct', () => {
    // `…-video-codec` and `…-audio-codec` are two facets that must read "Video codec"
    // and "Audio codec"; a last-segment key would collapse them into one string.
    expect(facetLabelKey('fld-system-asset-video-codec')).toBe(
      'search:FACETS.FLD_SYSTEM_ASSET_VIDEO_CODEC'
    );
    expect(facetLabelKey('fld-system-asset-audio-codec')).toBe(
      'search:FACETS.FLD_SYSTEM_ASSET_AUDIO_CODEC'
    );
  });
});

describe('facetLabel', () => {
  it('prefers a translation over the backend label', () => {
    const t = translator({ 'search:FACETS.ASSET_TYPE': "Type d'actif" });
    // The backend label is English; the translation must win, which is the whole fix.
    expect(facetLabel('asset_type', 'Media type', t)).toBe("Type d'actif");
  });

  it('falls back to the backend label when the UI has no translation', () => {
    const t = translator({});
    // An author-defined facet the UI has never heard of still gets the most
    // specific name available rather than a raw key.
    expect(facetLabel('house_style', 'House style', t)).toBe('House style');
  });

  it('falls back to the humanized id when there is no translation and no label', () => {
    const t = translator({});
    expect(facetLabel('shot_type', null, t)).toBe('Shot type');
  });

  it('treats a blank backend label as absent', () => {
    // `||` not `??`: a binding with a blank logical name arrives as "", which would
    // otherwise render an EMPTY heading above a working facet.
    const t = translator({});
    expect(facetLabel('asset_type', '   ', t)).toBe('Asset type');
  });

  it('resolves without a translator, for non-rendering callers', () => {
    expect(facetLabel('asset_type', 'Media type')).toBe('Media type');
    expect(facetLabel('asset_type')).toBe('Asset type');
  });

  it('passes the humanized fallback as defaultValue, never a bare key', () => {
    const t = translator({});
    facetLabel('shot_type', null, t);
    expect(t).toHaveBeenCalledWith('search:FACETS.SHOT_TYPE', {
      defaultValue: 'Shot type',
    });
  });
});

describe('facetValueLabel', () => {
  it('words the analysis status values with the entity badge strings', () => {
    const t = translator({
      'entities:ANALYSIS_STATUS.LIVE': 'Live, updating',
      'entities:ANALYSIS_STATUS.FINAL': 'Final',
    });
    expect(facetValueLabel('entity.analysisStatus', 'live', t)).toBe('Live, updating');
    expect(facetValueLabel('entity.analysisStatus', 'final', t)).toBe('Final');
  });

  it('renders every other value as written', () => {
    const t = translator({ 'entities:ANALYSIS_STATUS.LIVE': 'Live, updating' });
    expect(facetValueLabel('asset.tags', 'live', t)).toBe('live');
    expect(facetValueLabel('entity.analysisStatus', 'pending', t)).toBe('pending');
    expect(facetValueLabel('entity.analysisStatus', 'live')).toBe('live');
  });

  it('has a heading key for the analysis status facet', () => {
    expect(facetLabelKey('entity.analysisStatus')).toBe('search:FACETS.ENTITY_ANALYSIS_STATUS');
  });

  // The storage-tier facet's values are a closed vocabulary the asset UI already
  // translates (online / nearline / offline); rendering the raw value would show
  // English words beside a French heading.
  it('translates storage-tier values through the assets STORAGE_TIER vocabulary', () => {
    const t = vi.fn((key: string, { defaultValue }: { defaultValue: string }) =>
      key === 'assets:STORAGE_TIER.OFFLINE' ? 'Hors ligne' : defaultValue
    );
    expect(facetValueLabel('asset.storageTier', 'offline', t)).toBe('Hors ligne');
    expect(t).toHaveBeenCalledWith('assets:STORAGE_TIER.OFFLINE', { defaultValue: 'offline' });
  });

  it('shows an unknown tier value as it is rather than hiding it', () => {
    const t = (_key: string, { defaultValue }: { defaultValue: string }) => defaultValue;
    expect(facetValueLabel('asset.storageTier', 'glacier', t)).toBe('glacier');
  });

  it('leaves every other facet value untouched', () => {
    const t = vi.fn();
    expect(facetValueLabel('asset.format', 'mp4', t)).toBe('mp4');
    expect(t).not.toHaveBeenCalled();
  });
});
