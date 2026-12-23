/**
 * The inspector's copy of the component contract table — pinned against what the server's
 * `COMPONENT_CONTRACTS` declares as of the relationship-sourced map and timeline:
 *
 * - `map` and `timeline` read a `relationshipProfile` (`consumes_relationship_profile`);
 * - only `map` reads `style.size` (`consumes_size_preset`);
 * - the `linking` toggle has an effect only on the components wired to the link bus.
 *
 * A set that lags the server offers an author less than they could do; a set that runs
 * ahead offers a control the publish gate reports as inert. Both are pinned here.
 */

import { describe, expect, it } from 'vitest';
import {
  DIRECTION_COMPONENTS,
  DUAL_SOURCE_COMPONENTS,
  FIELD_COMPONENTS,
  LINKABLE_COMPONENTS,
  NAMESPACE_COMPONENTS,
  PROFILE_COMPONENTS,
  SEGMENT_COMPONENTS,
  SEGMENT_FIELD_DEFAULTS,
  SIZE_COMPONENTS,
  authorablePlacementsFor,
  hasBindings,
  hasDualSources,
  hasStylePresets,
  readsDensity,
  readsLinking,
  readsRelationshipProfile,
  readsSize,
} from '../componentCapabilities';

describe('the relationship-profile readers', () => {
  it('include the map and the timeline, beside the four relationship components', () => {
    expect([...PROFILE_COMPONENTS].sort()).toEqual(
      [
        'hierarchy-cards',
        'map',
        'relationship-list',
        'relationship-table',
        'segment-bar',
        'sequence-strip',
        'timeline',
      ].sort()
    );
    expect(readsRelationshipProfile('map')).toBe(true);
    expect(readsRelationshipProfile('timeline')).toBe(true);
    expect(readsRelationshipProfile('field-group')).toBe(false);
  });

  it('name the map and the timeline as the two-source components, and both still bind fields', () => {
    expect([...DUAL_SOURCE_COMPONENTS].sort()).toEqual(['map', 'timeline']);
    for (const component of DUAL_SOURCE_COMPONENTS) {
      // "Own fields" is still offered — the profile is a SECOND source, not a replacement.
      expect(FIELD_COMPONENTS.has(component)).toBe(true);
      expect(hasDualSources(component)).toBe(true);
    }
    expect(hasDualSources('relationship-list')).toBe(false);
  });
});

describe('the size preset', () => {
  it('is read by the map alone', () => {
    expect([...SIZE_COMPONENTS]).toEqual(['map']);
    expect(readsSize('map')).toBe(true);
    for (const component of ['timeline', 'asset-gallery', 'relationship-list', 'help-block']) {
      expect(readsSize(component)).toBe(false);
    }
  });

  it('gives the map a Style tab with something on it', () => {
    expect(hasStylePresets('map', undefined)).toBe(true);
    // The timeline reads no preset at all.
    expect(hasStylePresets('timeline', undefined)).toBe(false);
  });
});

describe('the linking toggle', () => {
  it('is offered only on the components wired to the link bus', () => {
    expect([...LINKABLE_COMPONENTS].sort()).toEqual(
      ['map', 'relationship-list', 'relationship-table', 'timeline'].sort()
    );
    // Profile readers that draw neighbours / ancestors are NOT on the bus.
    expect(readsLinking('sequence-strip')).toBe(false);
    expect(readsLinking('hierarchy-cards')).toBe(false);
    for (const component of LINKABLE_COMPONENTS) {
      // The link key IS the profile's relationship, so every linkable component reads one.
      expect(PROFILE_COMPONENTS.has(component)).toBe(true);
    }
  });
});

describe('the facts strip and the segment bar', () => {
  it('a facts strip binds a namespace and fields like a field group, and is not editable', () => {
    expect(NAMESPACE_COMPONENTS.has('facts-strip')).toBe(true);
    expect(FIELD_COMPONENTS.has('facts-strip')).toBe(true);
    expect(hasBindings('facts-strip')).toBe(true);
    expect(readsRelationshipProfile('facts-strip')).toBe(false);
  });

  it('a segment bar reads a relationship, a direction and two range fields, and joins no bus', () => {
    expect(readsRelationshipProfile('segment-bar')).toBe(true);
    expect(DIRECTION_COMPONENTS.has('segment-bar')).toBe(true);
    expect(SEGMENT_COMPONENTS.has('segment-bar')).toBe(true);
    expect(hasBindings('segment-bar')).toBe(true);
    expect(readsLinking('segment-bar')).toBe(false);
    expect(hasDualSources('segment-bar')).toBe(false);
    expect(SEGMENT_FIELD_DEFAULTS).toEqual({ startField: 'startTime', endField: 'endTime' });
  });

  it('draws no density, no size and no row action slot on either', () => {
    for (const component of ['facts-strip', 'segment-bar']) {
      expect(hasStylePresets(component, undefined)).toBe(false);
      expect(authorablePlacementsFor(component)).toEqual(['section']);
    }
  });

  it('the tiles renderer reads no density preset (it is a fixed dense grid)', () => {
    expect(readsDensity('relationship-list', 'tiles')).toBe(false);
  });
});
