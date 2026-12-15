/**
 * The default page's definition, generated for a type with no designed view.
 *
 * Pure: a definition in, assertions on its sections out. What the shell does with a
 * definition is `EntityViewRoute.test.tsx`'s subject.
 */

import { describe, expect, it } from 'vitest';
import type { RelationshipTypeOption } from '../../api';
import { defaultViewBody, type DefaultViewInput } from '../defaultView';

const LABELS = { otherDetails: 'Other', assets: 'Assets', relatedEntities: 'Related' };

function counts(
  relationships: Array<[string, string, number]>,
  assets = 0
): DefaultViewInput['summary'] {
  return {
    counts: {
      relationships: relationships.map(([relationshipType, direction, count]) => ({
        relationshipType,
        direction,
        count,
      })),
      assets: { total: assets, byType: [] },
    },
  };
}

function build(input: Partial<DefaultViewInput> = {}) {
  return defaultViewBody({
    entityTypeId: 'organization',
    labels: LABELS,
    namespaceLabel: (namespace) => `label:${namespace}`,
    ...input,
  });
}

const catalog = (
  rows: Array<{ id: string; displayName: string; reverseLabel?: string }>
): RelationshipTypeOption[] =>
  rows.map((row) => ({ reverseLabel: '', ...row }) as unknown as RelationshipTypeOption);

describe('defaultViewBody', () => {
  it('is a stacked page for the entity type, with a header and no authored actions', () => {
    const body = build();
    expect(body.entityTypeId).toBe('organization');
    expect(body.arrangement).toBe('stacked');
    expect(body.header?.titleBinding).toBe('name');
    expect(body.actions).toEqual([]);
  });

  it('places nothing for an entity that holds nothing', () => {
    const body = build({ entity: { metadata: {} }, summary: counts([]) });
    expect(body.sections).toEqual([]);
    expect(body.graph?.enabled).toBe(false);
  });

  it('places one relationship section per group that has links, largest first', () => {
    const body = build({
      summary: counts([
        ['mentions', 'incoming', 3],
        ['has-key-entity', 'incoming', 40],
        ['affiliated-with', 'outgoing', 0],
        ['about-topic', 'incoming', 12],
      ]),
    });
    const relationships = (body.sections ?? []).filter((s) => s.component === 'relationship-list');
    expect(relationships.map((s) => s.relationshipProfile?.relationshipType)).toEqual([
      'has-key-entity',
      'about-topic',
      'mentions',
    ]);
    // The group with no links gets no section: nobody placed it, so empty is only noise.
    expect(JSON.stringify(body.sections)).not.toContain('affiliated-with');
  });

  it('binds the direction the summary states, so it is never derived', () => {
    // A self-referential type links in both directions. Deriving the direction from the
    // catalog cannot tell the two apart; the summary names each.
    const body = build({
      summary: counts([
        ['same-as', 'outgoing', 2],
        ['same-as', 'incoming', 5],
      ]),
    });
    const relationships = (body.sections ?? []).filter((s) => s.component === 'relationship-list');
    expect(relationships.map((s) => s.bindings?.direction)).toEqual(['incoming', 'outgoing']);
    // Two sections of one type need two ids: ids are DOM anchors and React keys.
    expect(new Set(relationships.map((s) => s.id)).size).toBe(2);
  });

  it('previews and pages every relationship section, the lead one a little longer', () => {
    const body = build({
      summary: counts([
        ['about-topic', 'incoming', 376],
        ['has-key-entity', 'incoming', 306],
      ]),
    });
    const [lead, second] = (body.sections ?? []).filter((s) => s.component === 'relationship-list');
    expect(lead.relationshipProfile?.previewSize).toBe(8);
    expect(second.relationshipProfile?.previewSize).toBe(5);
    for (const section of [lead, second]) {
      expect(section.relationshipProfile?.pageSize).toBe(25);
      expect(section.relationshipProfile?.renderer).toBe('list');
    }
    // The lead section opens the page at full width.
    expect(lead.placement).toEqual({ zone: 'a', span: 2 });
  });

  it('heads a section with the catalog name, read from the side the page is on', () => {
    const body = build({
      summary: counts([
        ['has-key-entity', 'incoming', 4],
        ['affiliated-with', 'outgoing', 2],
        ['mentions', 'incoming', 1],
        ['custom-link_type', 'outgoing', 1],
      ]),
      relationshipTypes: catalog([
        { id: 'has-key-entity', displayName: 'Key Entities', reverseLabel: 'Key for' },
        { id: 'affiliated-with', displayName: 'Affiliated With', reverseLabel: 'Members' },
        // No reverse label: the display name is the only name there is.
        { id: 'mentions', displayName: 'Mentions' },
      ]),
    });
    const label = (type: string) =>
      body.sections?.find((s) => s.relationshipProfile?.relationshipType === type)?.label;
    expect(label('has-key-entity')).toBe('Key for');
    expect(label('affiliated-with')).toBe('Affiliated With');
    expect(label('mentions')).toBe('Mentions');
    // Not in the catalog: a readable heading from the id, never the "Section" default.
    expect(label('custom-link_type')).toBe('Custom link type');
  });

  it('gives every section a heading, including before the catalog has loaded', () => {
    const body = build({
      entity: { metadata: { 'entity.organization': { orgType: 'x' }, sortName: 'x' } },
      summary: counts([['has-key-entity', 'incoming', 4]], 2),
      relationshipTypes: undefined,
    });
    expect(body.sections?.length).toBeGreaterThan(0);
    for (const section of body.sections ?? []) expect(section.label?.trim()).toBeTruthy();
  });

  it('places a metadata table per governed namespace, bound, and a group for loose fields', () => {
    const body = build({
      entity: {
        metadata: {
          'entity.organization': { orgType: 'company' },
          'blk-1234': { keyArt: '/x' },
          sortName: 'Acme',
          note: 'loose',
        },
      },
      summary: counts([]),
    });
    const tables = (body.sections ?? []).filter((s) => s.component === 'metadata-table');
    // Bound, so none of them can render the "No namespace bound" authoring notice.
    expect(tables.map((s) => s.bindings?.namespace)).toEqual(['blk-1234', 'entity.organization']);
    expect(tables.map((s) => s.label)).toEqual(['label:blk-1234', 'label:entity.organization']);
    const loose = (body.sections ?? []).filter((s) => s.component === 'field-group');
    expect(loose).toHaveLength(1);
    expect(loose[0].label).toBe('Other');
  });

  it('places the asset gallery only when the entity has assets', () => {
    const none = build({ summary: counts([['mentions', 'incoming', 1]], 0) });
    expect(none.sections?.some((s) => s.component === 'asset-gallery')).toBe(false);
    const some = build({ summary: counts([['mentions', 'incoming', 1]], 4) });
    expect(some.sections?.some((s) => s.component === 'asset-gallery')).toBe(true);
  });

  it('adds the whole-neighbourhood section and the graph only when there are links', () => {
    const linked = build({ summary: counts([['mentions', 'incoming', 1]]) });
    const last = (linked.sections ?? [])[(linked.sections ?? []).length - 1];
    expect(last?.component).toBe('entity-graph');
    expect(linked.graph?.enabled).toBe(true);

    const unlinked = build({ entity: { metadata: { note: 'x' } }, summary: counts([]) });
    expect(unlinked.sections?.some((s) => s.component === 'entity-graph')).toBe(false);
    expect(unlinked.graph?.enabled).toBe(false);
  });

  it('fills both columns: relationships alternate when there is no side column', () => {
    const body = build({
      summary: counts([
        ['a', 'incoming', 9],
        ['b', 'incoming', 8],
        ['c', 'incoming', 7],
        ['d', 'incoming', 6],
      ]),
    });
    const zones = (body.sections ?? [])
      .filter((s) => s.component === 'relationship-list')
      .map((s) => (s.placement as { zone?: string }).zone);
    expect(zones).toEqual(['a', 'a', 'b', 'a']);
  });

  it('keeps relationships left and the side column right when both exist', () => {
    const body = build({
      entity: { metadata: { note: 'x' } },
      summary: counts(
        [
          ['a', 'incoming', 9],
          ['b', 'incoming', 8],
          ['c', 'incoming', 7],
        ],
        1
      ),
    });
    const zoneOf = (component: string) =>
      (body.sections ?? [])
        .filter((s) => s.component === component)
        .map((s) => (s.placement as { zone?: string }).zone);
    expect(zoneOf('relationship-list')).toEqual(['a', 'a', 'a']);
    expect(zoneOf('field-group')).toEqual(['b']);
    expect(zoneOf('asset-gallery')).toEqual(['b']);
  });

  it('ignores a malformed count row rather than placing a section that cannot read', () => {
    const body = build({
      summary: counts([
        ['', 'incoming', 3],
        ['mentions', 'both', 3],
        ['mentions', 'incoming', 2],
      ]),
    });
    const relationships = (body.sections ?? []).filter((s) => s.component === 'relationship-list');
    expect(relationships).toHaveLength(1);
    expect(relationships[0].bindings?.direction).toBe('incoming');
  });

  it('is stable: the same input yields the same definition', () => {
    const input = {
      entity: { metadata: { 'entity.topic': { a: 1 }, note: 'x' } },
      summary: counts(
        [
          ['b', 'incoming', 2],
          ['a', 'incoming', 2],
        ],
        1
      ),
    };
    expect(build(input)).toEqual(build(input));
    // Equal counts order by type id, so a refetch cannot reshuffle the page.
    const order = (build(input).sections ?? [])
      .filter((s) => s.component === 'relationship-list')
      .map((s) => s.relationshipProfile?.relationshipType);
    expect(order).toEqual(['a', 'b']);
  });
});
