/**
 * The heading of a section that ships without a label. The case that prompted it: the
 * story page drew two cards titled "Section".
 */

import { describe, expect, it } from 'vitest';
import { sectionHeading } from '../sectionHeading';
import type { ViewSectionDefinition } from '../types';

const t = (key: string) => key;
const UNTITLED = 'UNTITLED';

function section(overrides: Partial<ViewSectionDefinition>): ViewSectionDefinition {
  return { id: 's', component: 'field-group', ...overrides } as ViewSectionDefinition;
}

describe('sectionHeading', () => {
  it('uses the authored label when there is one, whatever the component', () => {
    expect(sectionHeading(section({ label: 'Bio' }), t, UNTITLED)).toBe('Bio');
    expect(
      sectionHeading(section({ component: 'entity-graph', label: 'Network' }), t, UNTITLED)
    ).toBe('Network');
  });

  it('names a one-field section after its field, as the story summary card is', () => {
    const summary = section({ bindings: { fields: ['summary'] } });

    expect(sectionHeading(summary, t, UNTITLED)).toBe('Summary');
  });

  it('humanizes a camelCase field the way a table header does', () => {
    const recorded = section({ component: 'facts-strip', bindings: { fields: ['recordedDate'] } });

    expect(sectionHeading(recorded, t, UNTITLED)).toBe('Recorded date');
  });

  it.each([
    ['several fields', { fields: ['summary', 'format'] }],
    ['a whole namespace', { namespace: 'entity.story' }],
    ['no bindings', undefined],
    ['fields that are not names', { fields: [' ', 7] }],
  ])('calls a fields section with %s "Details"', (_, bindings) => {
    const many = section({ component: 'metadata-table', bindings } as never);

    expect(sectionHeading(many, t, UNTITLED)).toBe('VIEW_RENDERER.DEFAULT_HEADING_DETAILS');
  });

  it.each(['entity-graph', 'graph-launcher'])('calls an unlabelled %s "Related entities"', (c) => {
    expect(sectionHeading(section({ component: c }), t, UNTITLED)).toBe(
      'VIEW_RENDERER.DEFAULT_PAGE.RELATED_ENTITIES'
    );
  });

  it('keeps a relationship list on its own default heading', () => {
    const parts = section({
      component: 'relationship-list',
      relationshipProfile: { relationshipType: 'part-of-story' },
    });

    expect(sectionHeading(parts, t, UNTITLED)).toBe('RELATIONSHIP_HEADINGS.PARTS');
  });

  it('falls back to the untitled word only where nothing better is known', () => {
    const table = section({
      component: 'relationship-table',
      relationshipProfile: { relationshipType: 'has-participant' },
    });

    expect(sectionHeading(table, t, UNTITLED)).toBe(UNTITLED);
    expect(sectionHeading(section({ component: 'help-block' }), t, UNTITLED)).toBe(UNTITLED);
  });
});
