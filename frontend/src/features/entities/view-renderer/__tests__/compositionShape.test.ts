/**
 * The reader's single visibility filter, and the one rule it gained with the
 * A section whose ONLY source is a relationship type the
 * tenant does not publish is left out of the page. Platform pages bind optional,
 * package-shipped contracts (the character page's "Appears in scenes"), and on a tenant
 * that never installed the package such a section could only draw an empty list whose
 * link action the Entity Service would refuse.
 */
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

import {
  isSectionPublished,
  requiredRelationshipTypesOf,
  visibleSectionsOf,
} from '../compositionShape';
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

const CONTEXT = { entityId: 'e-1', entityType: 'character', version: 1 };

function section(
  overrides: Partial<ViewSectionDefinition> & { id: string }
): ViewSectionDefinition {
  return {
    component: 'relationship-list',
    label: overrides.id,
    ...overrides,
  } as ViewSectionDefinition;
}

function body(sections: ViewSectionDefinition[]): ViewDefinitionBody {
  return { schemaVersion: '1', entityTypeId: 'character', sections } as ViewDefinitionBody;
}

describe('requiredRelationshipTypesOf', () => {
  it('names the bound type of a relationship-only component, normalised', () => {
    const list = section({
      id: 'a',
      relationshipProfile: { relationshipType: ' Features-Character ' },
    });
    expect(requiredRelationshipTypesOf(list)).toEqual(['features-character']);
    for (const component of ['relationship-table', 'sequence-strip', 'hierarchy-cards'] as const) {
      expect(
        requiredRelationshipTypesOf(
          section({ id: component, component, relationshipProfile: { relationshipType: 'set-in' } })
        )
      ).toEqual(['set-in']);
    }
  });

  it('names both hops when the profile has a via', () => {
    const shotAt = section({
      id: 'shot-at',
      relationshipProfile: {
        relationshipType: 'represents',
        via: { relationshipType: 'uses-location', direction: 'outgoing' },
      },
    });
    expect(requiredRelationshipTypesOf(shotAt)).toEqual(['represents', 'uses-location']);
  });

  it('asks nothing of a map or timeline that also plots the page’s own fields', () => {
    const own = section({
      id: 'map',
      component: 'map',
      bindings: { fields: ['coordinates'] },
      relationshipProfile: { relationshipType: 'uses-location' },
    });
    expect(requiredRelationshipTypesOf(own)).toEqual([]);
    const related = section({
      id: 'map-2',
      component: 'map',
      relationshipProfile: { relationshipType: 'uses-location' },
    });
    expect(requiredRelationshipTypesOf(related)).toEqual(['uses-location']);
  });

  it('asks nothing of a section with no profile, or a component that reads none', () => {
    expect(requiredRelationshipTypesOf(section({ id: 'unbound' }))).toEqual([]);
    expect(
      requiredRelationshipTypesOf(
        section({
          id: 'g',
          component: 'asset-gallery',
          relationshipProfile: { relationshipType: 'x' },
        })
      )
    ).toEqual([]);
  });
});

describe('visibleSectionsOf', () => {
  const appearsIn = section({
    id: 'appears-in',
    relationshipProfile: { relationshipType: 'features-character' },
  });
  const portrayedBy = section({
    id: 'portrayed-by',
    relationshipProfile: { relationshipType: 'depicts' },
  });
  const about = section({ id: 'about', component: 'field-group' });

  it('keeps every section until a catalog has been read', () => {
    const ids = visibleSectionsOf(body([about, portrayedBy, appearsIn]), CONTEXT).map((s) => s.id);
    expect(ids).toEqual(['about', 'portrayed-by', 'appears-in']);
  });

  it('leaves out a section bound to a type the read catalog does not publish', () => {
    const published = new Set(['depicts', 'basedin']);
    const ids = visibleSectionsOf(body([about, portrayedBy, appearsIn]), {
      ...CONTEXT,
      publishedRelationshipTypes: published,
    }).map((s) => s.id);
    expect(ids).toEqual(['about', 'portrayed-by']);
    expect(isSectionPublished(appearsIn, published)).toBe(false);
  });

  it('keeps it once the tenant publishes the type', () => {
    const ids = visibleSectionsOf(body([portrayedBy, appearsIn]), {
      ...CONTEXT,
      publishedRelationshipTypes: new Set(['depicts', 'features-character']),
    }).map((s) => s.id);
    expect(ids).toEqual(['portrayed-by', 'appears-in']);
  });

  it('leaves out a via section when either hop is unpublished', () => {
    const shotAt = section({
      id: 'shot-at',
      relationshipProfile: {
        relationshipType: 'represents',
        via: { relationshipType: 'uses-location', direction: 'outgoing' },
      },
    });
    expect(isSectionPublished(shotAt, new Set(['represents']))).toBe(false);
    expect(isSectionPublished(shotAt, new Set(['represents', 'uses-location']))).toBe(true);
  });
});
