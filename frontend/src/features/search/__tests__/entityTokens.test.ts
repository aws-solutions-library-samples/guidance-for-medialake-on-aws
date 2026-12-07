/**
 * Entity tokens — the sigil decides the side.
 *
 * `#` is the entity-graph side (scope, type, named entity on the entity rail); `@` is the media
 * side (`filters.entities`). The same shape is read under either sigil. An unresolvable token
 * stays literal text.
 */
import { describe, expect, it } from 'vitest';

import {
  ENTITY_FIELDS,
  compileEntityTokens,
  scanEntityTokens,
  serializeEntityToken,
  type EntityTokenResolver,
} from '../entityTokens';

const TYPES = new Set(['person', 'location', 'topic']);
const ENTITIES: Record<string, { id: string; type: string }> = {
  'jordan-ellery': { id: 'e-ellery', type: 'person' },
  'jordan ellery': { id: 'e-ellery', type: 'person' },
  'new-york': { id: 'e-nyc', type: 'location' },
  Politics: { id: 'e-politics', type: 'topic' },
};

const resolve: EntityTokenResolver = (parts, sigil) => {
  if (parts.type && parts.value) {
    const hit = ENTITIES[parts.value];
    return hit && hit.type === parts.type ? { entityId: hit.id, label: parts.value } : null;
  }
  const single = parts.type ?? parts.value ?? '';
  if (TYPES.has(single)) return { typeId: single, label: single };
  // A bare `@value` is a facet value, never an entity (the route's resolver does the same).
  if (sigil === '@') return null;
  const hit = ENTITIES[single];
  return hit ? { entityId: hit.id, label: single } : null;
};

describe('scanning', () => {
  it('reads the three forms under either sigil', () => {
    expect(scanEntityTokens('#person').map((t) => t.parts)).toEqual([{ value: 'person' }]);
    expect(scanEntityTokens('#person:jordan-ellery').map((t) => t.parts)).toEqual([
      { type: 'person', value: 'jordan-ellery' },
    ]);
    expect(scanEntityTokens('#person: x').map((t) => t.parts)[0]).toEqual({ type: 'person' });
    expect(scanEntityTokens('@topic:Politics', '@').map((t) => t.parts)).toEqual([
      { type: 'topic', value: 'Politics' },
    ]);
    expect(scanEntityTokens('@topic:Politics')).toEqual([]);
  });

  it('round-trips through serialize, under either sigil', () => {
    expect(serializeEntityToken({ type: 'person', value: 'e-1' })).toBe('#person:e-1');
    expect(serializeEntityToken({ type: 'person' })).toBe('#person');
    expect(serializeEntityToken({ value: 'jamie' })).toBe('#jamie');
    expect(serializeEntityToken({ type: 'topic', value: 'Politics' }, '@')).toBe('@topic:Politics');
    expect(serializeEntityToken({ type: 'topic' }, '@')).toBe('@topic');
  });
});

describe('the # side', () => {
  it('#type filters the ENTITY rail by type and never touches media', () => {
    const out = compileEntityTokens({ text: '#person', resolve });
    expect(out.entityValues).toEqual({ [ENTITY_FIELDS.entityType]: ['person'] });
    expect(out.mediaEntityIds).toEqual([]);
    expect(out.mediaTypeIds).toEqual([]);
    expect(out.hasEntityTokens).toBe(true);
    expect(out.query).toBe('');
  });

  it('#type beside text keeps the text as the entity query, still on the entity side', () => {
    const out = compileEntityTokens({ text: '#topic politics', resolve });
    expect(out.entityValues).toEqual({ [ENTITY_FIELDS.entityType]: ['topic'] });
    expect(out.query).toBe('politics');
    expect(out.hasEntityTokens).toBe(true);
    expect(out.mediaTypeIds).toEqual([]);
  });

  it('#type:Name selects that entity on the entity rail — not a media filter', () => {
    const out = compileEntityTokens({ text: '#person:jordan-ellery sunset', resolve });
    expect(out.selectedEntityIds).toEqual(['e-ellery']);
    expect(out.mediaEntityIds).toEqual([]);
    expect(out.query).toBe('sunset');
    expect(out.hasEntityTokens).toBe(true);
    expect(out.resolved).toEqual([
      { raw: '#person:jordan-ellery', sigil: '#', entityId: 'e-ellery', label: 'jordan-ellery' },
    ]);
  });

  it('resolves the bare #name when the name is known', () => {
    const out = compileEntityTokens({ text: '#jordan-ellery', resolve });
    expect(out.selectedEntityIds).toEqual(['e-ellery']);
  });

  it('refuses a qualified token whose type does not match the entity', () => {
    const out = compileEntityTokens({ text: '#location:jordan-ellery', resolve });
    expect(out.selectedEntityIds).toEqual([]);
    expect(out.unresolved).toEqual(['#location:jordan-ellery']);
    expect(out.query).toBe('#location:jordan-ellery');
    // Still the entity side: the reader typed `#`.
    expect(out.hasEntityTokens).toBe(true);
  });
});

describe('the @ side', () => {
  it('@type selects media linked to any entity of that type', () => {
    const out = compileEntityTokens({ text: '@topic', resolve });
    expect(out.hasMediaTokens).toBe(true);
    expect(out.mediaTypeIds).toEqual(['topic']);
    expect(out.entityValues).toEqual({});
    expect(out.hasEntityTokens).toBe(false);
    expect(out.query).toBe('');
  });

  it('@type:Name selects media linked to that entity; text stays as media text', () => {
    const out = compileEntityTokens({ text: '@topic:Politics election', resolve });
    expect(out.mediaEntityIds).toEqual(['e-politics']);
    expect(out.query).toBe('election');
    expect(out.hasEntityTokens).toBe(false);
    expect(out.resolved[0]).toMatchObject({
      raw: '@topic:Politics',
      sigil: '@',
      entityId: 'e-politics',
    });
  });

  it('leaves a facet token alone: it belongs to the @ facet grammar', () => {
    const out = compileEntityTokens({ text: '@format:mp4 @mp4 sunset', resolve });
    expect(out.query).toBe('@format:mp4 @mp4 sunset');
    expect(out.unresolved).toEqual([]);
    expect(out.mediaEntityIds).toEqual([]);
    expect(out.mediaTypeIds).toEqual([]);
  });

  it('both sides in one query: each sigil feeds its own rail', () => {
    const out = compileEntityTokens({ text: '#person:jordan-ellery @topic:Politics', resolve });
    expect(out.selectedEntityIds).toEqual(['e-ellery']);
    expect(out.mediaEntityIds).toEqual(['e-politics']);
    expect(out.hasEntityTokens).toBe(true);
    expect(out.query).toBe('');
  });
});

describe('the safety rule', () => {
  it('leaves an unresolvable # token in the query verbatim', () => {
    const out = compileEntityTokens({ text: '#nonsense sunset', resolve });
    expect(out.query).toBe('#nonsense sunset');
    expect(out.unresolved).toEqual(['#nonsense']);
  });

  it('cuts a half-typed # token without making it a filter', () => {
    const out = compileEntityTokens({ text: '#person: sunset', resolve });
    expect(out.query).toBe('sunset');
    expect(out.entityValues).toEqual({ [ENTITY_FIELDS.entityType]: ['person'] });
  });

  it('deduplicates a repeated entity', () => {
    const out = compileEntityTokens({ text: '#person:jordan-ellery #jordan-ellery', resolve });
    expect(out.selectedEntityIds).toEqual(['e-ellery']);
  });
});

describe('a lone # means entities', () => {
  it('compiles a bare # to the entity view with nothing narrowed', () => {
    const out = compileEntityTokens({ text: '#', resolve });
    expect(out.query).toBe('');
    expect(out.hasEntityTokens).toBe(true);
    expect(out.bareEntitySigil).toBe(true);
    expect(out.entityValues).toEqual({});
  });

  it('tolerates surrounding whitespace', () => {
    expect(compileEntityTokens({ text: '  #  ', resolve }).bareEntitySigil).toBe(true);
  });

  it('does not treat # inside text as the lone form, and a lone @ is text', () => {
    expect(compileEntityTokens({ text: 'a # b', resolve }).bareEntitySigil).toBe(false);
    const at = compileEntityTokens({ text: 'a @ b', resolve });
    expect(at.query).toBe('a @ b');
    expect(at.hasEntityTokens).toBe(false);
  });
});

describe('hasMediaTokens — the @ side was asked for', () => {
  it('is set by any @ token, resolved or not, and never by # tokens or plain text', () => {
    expect(compileEntityTokens({ text: '@topic:Politics x', resolve }).hasMediaTokens).toBe(true);
    // An unresolved `@` (a facet value, or not yet known) still names the media side.
    expect(compileEntityTokens({ text: '@mp4 sunset', resolve }).hasMediaTokens).toBe(true);
    expect(compileEntityTokens({ text: '#person', resolve }).hasMediaTokens).toBe(false);
    expect(compileEntityTokens({ text: 'sunset', resolve }).hasMediaTokens).toBe(false);
    expect(compileEntityTokens({ text: '#', resolve }).hasMediaTokens).toBe(false);
  });
});
