/**
 * Related-tab section composition — direction-respecting matrix.
 */
import { describe, it, expect } from 'vitest';
import {
  composeSections,
  humanizeRelationshipType,
  isRelatedEmpty,
  originRenditionName,
  DERIVATION_TYPE,
} from '../related-model';
import type { AssetRelationship } from '../../../../api/relationships';

const rel = (
  type: string,
  source: string,
  target: string,
  metadata: Record<string, unknown> = {}
): AssetRelationship => ({ sourceAssetId: source, targetAssetId: target, type, metadata });

describe('composeSections', () => {
  it('splits derivation edges by direction and pools the rest as linked', () => {
    const sections = composeSections(
      'ast-me',
      [
        rel(DERIVATION_TYPE, 'ast-me', 'ast-parent', { title: 'Launch Film' }),
        rel('USES', 'ast-me', 'ast-project'),
      ],
      [
        rel(DERIVATION_TYPE, 'ast-clip', 'ast-me', { label: 'Social 15s' }),
        rel('GROUPED_WITH', 'ast-bts', 'ast-me'),
      ]
    );

    expect(sections.derivedFrom).toHaveLength(1);
    expect(sections.derivedFrom[0]).toMatchObject({
      otherAssetId: 'ast-parent',
      direction: 'outgoing',
      name: 'Launch Film',
    });

    expect(sections.derivedFromThis).toHaveLength(1);
    expect(sections.derivedFromThis[0]).toMatchObject({
      otherAssetId: 'ast-clip',
      direction: 'incoming',
      name: 'Social 15s',
    });

    expect(sections.linked.map((r) => [r.type, r.otherAssetId, r.direction])).toEqual([
      ['USES', 'ast-project', 'outgoing'],
      ['GROUPED_WITH', 'ast-bts', 'incoming'],
    ]);
  });

  it('reports empty only when all sections are empty', () => {
    expect(isRelatedEmpty(composeSections('a', [], []))).toBe(true);
    expect(isRelatedEmpty(composeSections('a', [rel('USES', 'a', 'b')], []))).toBe(false);
  });

  it('falls back to no name when metadata carries none (render shows the id)', () => {
    const sections = composeSections('a', [rel('USES', 'a', 'b')], []);
    expect(sections.linked[0].name).toBeUndefined();
    expect(sections.linked[0].otherAssetId).toBe('b');
  });

  it('humanizes underscore and hyphen relationship slugs consistently', () => {
    expect(humanizeRelationshipType('GROUPED_WITH')).toBe('Grouped With');
    expect(humanizeRelationshipType('editorial-link')).toBe('Editorial Link');
  });
});

describe('DERIVATION_TYPE matches the backend', () => {
  it('is the edge type the assets domain actually defines', () => {
    // It read DERIVED_AS_SUBASSET, which exists nowhere in the backend — so the API
    // could never return it, BOTH derivation sections were permanently empty, and a
    // real DERIVED_FROM edge fell through to "Linked assets" and lost its meaning.
    // Found when a saved derivative showed no link back to what generated it.
    expect(DERIVATION_TYPE).toBe('DERIVED_FROM');
  });

  it('puts a DERIVED_FROM edge in the derivation sections, not Linked', () => {
    const sections = composeSections(
      'ast-me',
      [{ type: 'DERIVED_FROM', sourceAssetId: 'ast-me', targetAssetId: 'ast-parent' } as never],
      [{ type: 'DERIVED_FROM', sourceAssetId: 'ast-clip', targetAssetId: 'ast-me' } as never]
    );
    expect(sections.derivedFrom.map((r) => r.otherAssetId)).toEqual(['ast-parent']);
    expect(sections.derivedFromThis.map((r) => r.otherAssetId)).toEqual(['ast-clip']);
    expect(sections.linked).toHaveLength(0);
  });

  it('still routes the other real edge types to Linked', () => {
    // The types the assets domain defines alongside it.
    const sections = composeSections(
      'ast-me',
      (
        [
          'ATTACHES_TO',
          'DUPLICATE_OF',
          'MEMBER_OF',
          'REFERENCES',
          'DEPENDS_ON',
          'GROUPED_WITH',
        ] as const
      ).map((type) => ({ type, sourceAssetId: 'ast-me', targetAssetId: 'ast-other' }) as never),
      []
    );
    expect(sections.linked).toHaveLength(6);
    expect(sections.derivedFrom).toHaveLength(0);
  });
});

describe('originRenditionName', () => {
  const row = (type: string, metadata: Record<string, unknown>) => ({
    otherAssetId: 'a',
    type,
    direction: 'outgoing' as const,
    metadata,
  });

  it('names the origin rendition by label, else its short external id', () => {
    expect(
      originRenditionName(
        row('DERIVED_FROM', { originRendition: { externalId: 'x', label: 'Programme' } })
      )
    ).toBe('Programme');
    expect(
      originRenditionName(
        row('DERIVED_FROM', {
          originRendition: { externalId: '087bd52b-1111-2222', representationId: 'rep-rend-1' },
        })
      )
    ).toBe('087bd52b');
  });

  it('is null on an edge without it or of another type', () => {
    expect(originRenditionName(row('DERIVED_FROM', {}))).toBeNull();
    expect(
      originRenditionName(row('REFERENCES', { originRendition: { externalId: 'x' } }))
    ).toBeNull();
  });
});
