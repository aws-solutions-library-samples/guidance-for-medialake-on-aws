/**
 * The metadata sections' model — the algebra, without a DOM.
 *
 * What is worth pinning here rather than in the rendered suite: the
 * `metadata-table` / `field-group` distinction the CONTRACT cannot express, the
 * `inlineEditing` annotation trap, and the three consequences of there being no
 * bulk entity metadata read (the version count, per-version provenance, and a
 * candidate with no production value).
 */

import { describe, expect, it, vi } from 'vitest';

import {
  activeVersionOf,
  candidateVersionOf,
  displayedVersion,
  fieldGroupNamespace,
  fieldsBinding,
  isFieldEditAffordanceOffered,
  isGateHeldCandidate,
  isInlineEditingEnabled,
  keyArtWriteField,
  keyArtWriteTarget,
  looseFieldValue,
  looseMetadataFields,
  namespaceBinding,
  namespaceValues,
  provenanceOf,
  sectionFieldEntries,
  splitLooseEntries,
  versionAuthorLabel,
  versionCountOf,
  versionsNewestFirst,
  splitTableEntries,
} from '../metadata/metadataSectionModel';
import type { EntityMetaVersion, EntityNamespaceVersions } from '../../api';
import type { Entity } from '../../types';
import type { ViewSectionDefinition } from '../types';

// Fixtures

function section(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return { id: 'sec-1', component: 'metadata-table', ...overrides };
}

/**
 * An entity with BOTH governed namespace payloads and loose scalars.
 *
 * Deliberately both: a fixture carrying only namespaces could not tell whether
 * `looseMetadataFields` partitions or merely enumerates, and a fixture carrying
 * only scalars could not tell whether `namespaceValues` reads the right key.
 */
function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'ent-1',
    entityTypeId: 'episode',
    name: 'Pilot',
    metadata: {
      'sch-episode': { runtime: '48m', airDate: '2024-03-01', synopsis: 'It begins.' },
      'sch-rights': { window: 'SVOD' },
      description: 'A loose scalar, set directly on the entity.',
      seasonNumber: 1,
    },
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '',
    createdBy: '',
    updatedAt: '',
    updatedBy: '',
    ...overrides,
  } as Entity;
}

function version(overrides: Partial<EntityMetaVersion> = {}): EntityMetaVersion {
  return { version: 1, createdBy: 'user-1', createdAt: '2024-03-01T00:00:00Z', ...overrides };
}

/**
 * `latestVersion` is derived from the rows unless a row states it, because on the
 * wire the two AGREE: `list_versioned_metadata` reads it off the alias row
 * (`alias_row["latest"]`) for the same chain it lists. A fixture pairing an empty
 * `versions` with a non-null `latestVersion` is a shape the server cannot send, and
 * pinning behaviour against it would pin a contract that does not exist. A row that
 * wants them to DISAGREE — the truncated-page case — says so explicitly.
 */
function versionsDoc(overrides: Partial<EntityNamespaceVersions> = {}): EntityNamespaceVersions {
  const base = {
    entityId: 'ent-1',
    namespace: 'sch-episode',
    aliases: { production: 2, candidate: null },
    versions: [version({ version: 1 }), version({ version: 2 })],
    ...overrides,
  };
  return {
    ...base,
    latestVersion:
      overrides.latestVersion !== undefined
        ? overrides.latestVersion
        : base.versions.length === 0
          ? null
          : Math.max(...base.versions.map((row) => row.version)),
  };
}

// The distinction the contract cannot express

describe('bindings', () => {
  it('reads a trimmed non-empty namespace and rejects every other shape', () => {
    expect(namespaceBinding(section({ bindings: { namespace: '  sch-episode ' } }))).toBe(
      'sch-episode'
    );
    expect(namespaceBinding(section({ bindings: { namespace: '   ' } }))).toBeNull();
    expect(namespaceBinding(section({ bindings: { namespace: 42 } }))).toBeNull();
    expect(namespaceBinding(section({ bindings: {} }))).toBeNull();
    expect(namespaceBinding(section())).toBeNull();
  });

  it('keeps the authored field order and drops non-string members', () => {
    expect(
      fieldsBinding(section({ bindings: { fields: ['synopsis', 7, 'runtime', '', 'airDate'] } }))
    ).toEqual(['synopsis', 'runtime', 'airDate']);
    expect(fieldsBinding(section({ bindings: { fields: [] } }))).toBeNull();
    expect(fieldsBinding(section({ bindings: { fields: 'synopsis' } }))).toBeNull();
  });
});

describe('sectionFieldEntries', () => {
  it('returns every field of the bound namespace when no field list is authored', () => {
    const entries = sectionFieldEntries(
      section({ bindings: { namespace: 'sch-episode' } }),
      entity()
    );
    expect(entries).toEqual([
      ['runtime', '48m'],
      ['airDate', '2024-03-01'],
      ['synopsis', 'It begins.'],
    ]);
  });

  /**
   * Authored order, and specifically an order that is neither the object's own key
   * order (`runtime, airDate, synopsis`) nor alphabetical (`airDate, runtime,
   * synopsis`) — so a fallback to either would fail this row.
   */
  it('returns the authored field order for a namespaced group, not object or alphabetical order', () => {
    const entries = sectionFieldEntries(
      section({
        component: 'field-group',
        bindings: { namespace: 'sch-episode', fields: ['synopsis', 'runtime'] },
      }),
      entity()
    );
    expect(entries).toEqual([
      ['synopsis', 'It begins.'],
      ['runtime', '48m'],
    ]);
  });

  it('renders an authored field with no recorded value as an undefined-valued row', () => {
    const entries = sectionFieldEntries(
      section({ bindings: { namespace: 'sch-episode', fields: ['synopsis', 'director'] } }),
      entity()
    );
    expect(entries).toEqual([
      ['synopsis', 'It begins.'],
      ['director', undefined],
    ]);
  });

  it('reads LOOSE metadata for a group with no namespace, excluding namespace payloads', () => {
    const entries = sectionFieldEntries(section({ component: 'field-group' }), entity());
    expect(entries).toEqual([
      ['description', 'A loose scalar, set directly on the entity.'],
      ['seasonNumber', 1],
    ]);
    expect(entries.map(([key]) => key)).not.toContain('sch-episode');
  });

  it('resolves an authored loose field from the entity itself before its metadata', () => {
    const entries = sectionFieldEntries(
      section({ component: 'field-group', bindings: { fields: ['name', 'description'] } }),
      entity()
    );
    expect(entries).toEqual([
      ['name', 'Pilot'],
      ['description', 'A loose scalar, set directly on the entity.'],
    ]);
  });

  /**
   * A loose field group must NOT reach into a governed namespace. Doing so would
   * render governed values with no version chrome, which is the one thing the versioning rule
   * forbids — so the namespace key resolves to `undefined` here on purpose.
   */
  it('does not resolve a governed namespace payload as a loose field value', () => {
    expect(looseFieldValue(entity(), 'sch-episode')).toBeUndefined();
    expect(looseFieldValue(entity(), 'seasonNumber')).toBe(1);
  });

  /** The entity payload races resolution, so the field list still resolves. */
  it('resolves from the definition alone when the entity has not landed', () => {
    const entries = sectionFieldEntries(
      section({ bindings: { namespace: 'sch-episode', fields: ['synopsis', 'runtime'] } }),
      undefined
    );
    expect(entries).toEqual([
      ['synopsis', undefined],
      ['runtime', undefined],
    ]);
    expect(namespaceValues(undefined, 'sch-episode')).toEqual({});
    expect(looseMetadataFields(undefined)).toEqual([]);
  });

  it('treats a non-object namespace mirror as no values rather than field rows', () => {
    const flat = entity({ metadata: { 'sch-episode': 'not-a-payload' } });
    expect(namespaceValues(flat, 'sch-episode')).toEqual({});
    expect(sectionFieldEntries(section({ bindings: { namespace: 'sch-episode' } }), flat)).toEqual(
      []
    );
  });
});

describe('fieldGroupNamespace', () => {
  const bio = section({ component: 'field-group', bindings: { fields: ['description'] } });
  const person = (metadata: Record<string, unknown>) =>
    entity({ entityTypeId: 'person', name: 'Jane Doe', metadata });

  it('renders the type namespace when the field lives only there', () => {
    const written = person({ 'entity.person': { description: 'Jane Doe, the minister, said…' } });
    expect(fieldGroupNamespace(bio, written)).toBe('entity.person');
    expect(
      sectionFieldEntries(
        { ...bio, bindings: { fields: ['description'], namespace: 'entity.person' } },
        written
      )
    ).toEqual([['description', 'Jane Doe, the minister, said…']]);
  });

  it('keeps the loose surface when a loose value exists, or when the namespace lacks the field', () => {
    expect(
      fieldGroupNamespace(
        bio,
        person({ description: 'Typed by a user.', 'entity.person': { description: 'Pipeline.' } })
      )
    ).toBeNull();
    expect(fieldGroupNamespace(bio, person({ 'entity.person': { birthDate: '1970' } }))).toBeNull();
    expect(fieldGroupNamespace(bio, undefined)).toBeNull();
  });

  it('never overrides a bound namespace', () => {
    const bound = section({ bindings: { namespace: 'sch-episode', fields: ['synopsis'] } });
    expect(fieldGroupNamespace(bound, person({ 'entity.person': { synopsis: 'x' } }))).toBe(
      'sch-episode'
    );
  });
});

describe('splitTableEntries', () => {
  const entries = [
    ['a', 1],
    ['b', undefined],
    ['c', 3],
    ['zeta', 4],
    ['alpha', 5],
  ] as const;
  const keys = (rows: ReadonlyArray<readonly [string, unknown]>) => rows.map(([k]) => k);
  const states = (map: Record<string, 'card' | 'more' | 'hidden'>) => (name: string) =>
    map[name] ?? 'card';

  it('draws every row in stored order while the block is unknown', () => {
    const { shown, more } = splitTableEntries(entries, [], states({ a: 'more' }), 'more');
    expect(keys(shown)).toEqual(['a', 'b', 'c', 'zeta', 'alpha']);
    expect(more).toEqual([]);
  });

  it("orders the rows by the block's order and puts the more fields behind the pill", () => {
    const { shown, more } = splitTableEntries(
      entries,
      ['c', 'b', 'a'],
      states({ a: 'more' }),
      'more'
    );
    expect(keys(shown)).toEqual(['c', 'b']);
    expect(keys(more)).toEqual(['a', 'alpha', 'zeta']);
  });

  it('drops a hidden field from both lists, and unnamed keys when they are hidden', () => {
    const { shown, more } = splitTableEntries(
      entries,
      ['c', 'b', 'a'],
      states({ a: 'more', b: 'hidden' }),
      'hidden'
    );
    expect(keys(shown)).toEqual(['c']);
    expect(keys(more)).toEqual(['a']);
  });

  it('keeps a named field with no value as a row, so the reader sees it exists', () => {
    const { shown } = splitTableEntries(entries, ['a', 'b'], states({}), 'more');
    expect(shown).toContainEqual(['b', undefined]);
  });

  it('has no cap: nine shown fields all show', () => {
    const nine = Array.from({ length: 9 }, (_, i) => [`f${i}`, i] as const);
    const { shown, more } = splitTableEntries(
      nine,
      nine.map(([k]) => k),
      states({}),
      'more'
    );
    expect(shown).toHaveLength(9);
    expect(more).toHaveLength(0);
  });
});

// The `inlineEditing` annotation trap

describe('isInlineEditingEnabled', () => {
  it('is true only for the literal true, so an omitted flag stays read-only', () => {
    expect(isInlineEditingEnabled(section({ inlineEditing: true }))).toBe(true);
    expect(isInlineEditingEnabled(section({ inlineEditing: false }))).toBe(false);
    expect(isInlineEditingEnabled(section())).toBe(false);
    // The trap spelled out: `!== false` would make this row `true`, because the
    // contract's `default: false` is an annotation no validator here applies.
    expect(section().inlineEditing).toBeUndefined();
  });
});

// The version chain (there is no bulk entity metadata read)

describe('the version chain', () => {
  it('reports the count from the rows, and nothing before the read lands', () => {
    expect(versionCountOf(undefined)).toBeNull();
    expect(versionCountOf(versionsDoc({ versions: [] }))).toBeNull();
    expect(versionCountOf(versionsDoc())).toBe(2);
    // The count is a COUNT, not the highest version number: a chain that starts at
    // 7 still has two entries.
    expect(
      versionCountOf(
        versionsDoc({
          versions: [version({ version: 7 }), version({ version: 8 })],
          latestVersion: 8,
        })
      )
    ).toBe(8);
  });

  /**
   * `versions.length` alone UNDER-reports.
   * `list_meta_versions` issues one `query` with no `LastEvaluatedKey` loop, so a
   * chain past the 1MB page arrives truncated — while `latestVersion` comes from the
   * single alias row and cannot be. The clamp takes the larger of the two, so
   * neither a truncated page nor a missing alias row can make the pill lie downward.
   */
  it('clamps the count with the alias row latestVersion when the listed page is short', () => {
    // The truncated page: one row in hand, an alias row that knows there are 412.
    expect(
      versionCountOf(versionsDoc({ versions: [version({ version: 412 })], latestVersion: 412 }))
    ).toBe(412);
    // And the other direction: no alias row at all, so the rows in hand still count
    // rather than collapsing the pill to absent.
    expect(
      versionCountOf(
        versionsDoc({
          versions: [version({ version: 1 }), version({ version: 2 })],
          latestVersion: null,
        })
      )
    ).toBe(2);
  });

  it('sorts newest-first without mutating the query array the endpoint sent ascending', () => {
    const doc = versionsDoc({
      versions: [version({ version: 1 }), version({ version: 2 }), version({ version: 3 })],
    });
    expect(versionsNewestFirst(doc).map((row) => row.version)).toEqual([3, 2, 1]);
    // The cached array is untouched — a mutating sort would reorder every other
    // consumer of the same query entry.
    expect(doc.versions.map((row) => row.version)).toEqual([1, 2, 3]);
  });

  it('holds a candidate only when one exists and production does not already point at it', () => {
    expect(isGateHeldCandidate(undefined)).toBe(false);
    expect(isGateHeldCandidate(versionsDoc({ aliases: { production: 2, candidate: null } }))).toBe(
      false
    );
    expect(isGateHeldCandidate(versionsDoc({ aliases: { production: 2, candidate: 2 } }))).toBe(
      false
    );
    expect(isGateHeldCandidate(versionsDoc({ aliases: { production: 2, candidate: 3 } }))).toBe(
      true
    );
  });

  /**
   * Correction 4's case: a candidate exists and there is NO production value at
   * all, so nothing iterating `entity.metadata` keys would ever see this namespace.
   */
  it('holds a candidate that has no production version to compare against', () => {
    const doc = versionsDoc({
      aliases: { production: null, candidate: 1 },
      versions: [version({ version: 1 })],
    });
    expect(activeVersionOf(doc)).toBeNull();
    expect(candidateVersionOf(doc)).toBe(1);
    expect(isGateHeldCandidate(doc)).toBe(true);
    expect(displayedVersion(doc)?.version).toBe(1);
  });

  it('shows the production version, falling back to the candidate and then the newest', () => {
    expect(
      displayedVersion(
        versionsDoc({
          aliases: { production: 1, candidate: 2 },
          versions: [version({ version: 1 }), version({ version: 2 })],
        })
      )?.version
    ).toBe(1);
    expect(
      displayedVersion(
        versionsDoc({
          aliases: { production: null, candidate: 2 },
          versions: [version({ version: 1 }), version({ version: 2 })],
        })
      )?.version
    ).toBe(2);
    expect(
      displayedVersion(
        versionsDoc({
          aliases: { production: null, candidate: null },
          versions: [version({ version: 4 }), version({ version: 9 })],
        })
      )?.version
    ).toBe(9);
    expect(displayedVersion(versionsDoc({ versions: [] }))).toBeNull();
  });
});

describe('provenanceOf', () => {
  it('marks model authorship and carries the per-version model id and confidence', () => {
    const line = provenanceOf(
      version({
        provenance: {
          origin: 'pipeline',
          actor: { kind: 'pipeline', id: 'p' },
          derivedFrom: [],
          writtenAt: 't',
          contributions: [
            {
              role: 'r',
              invocationId: 'i-clip-vit-l',
              assurance: 'asserted',
              model: {
                kind: 'model',
                id: 'clip-vit-l',
                coordinate: 'prov/clip-vit-l',
                nameAtWrite: 'clip-vit-l',
              },
            },
          ],
        },
        confidence: 0.82,
        createdBy: null as unknown as string,
      }),
      { runLabel: (ref) => `run ${ref}` }
    );
    expect(line).not.toBeNull();
    expect(line?.system).toBe(true);
    expect(line?.modelId).toBe('clip-vit-l');
    expect(line?.confidence).toBeCloseTo(0.82);
    expect(line?.author).toBe('clip-vit-l');
  });

  it('joins the model id with a shortened run reference when both are recorded', () => {
    const line = provenanceOf(
      version({
        provenance: {
          origin: 'pipeline',
          actor: { kind: 'pipeline', id: 'p' },
          derivedFrom: [],
          writtenAt: 't',
          contributions: [
            {
              role: 'r',
              invocationId: 'i-clip-vit-l',
              assurance: 'asserted',
              model: {
                kind: 'model',
                id: 'clip-vit-l',
                coordinate: 'prov/clip-vit-l',
                nameAtWrite: 'clip-vit-l',
              },
            },
          ],
        },
        createdByRunId: 'nr-aaaabbbb11112222',
      }),
      {
        runLabel: (ref) => `run ${ref}`,
      }
    );
    expect(line?.author).toBe('clip-vit-l · run 11112222');
  });

  it('names the writing user for a human write and carries no model or confidence', () => {
    const line = provenanceOf(version({ createdBy: 'user-9' }));
    expect(line?.system).toBe(false);
    expect(line?.author).toBe('user-9');
    expect(line?.modelId).toBeNull();
    expect(line?.confidence).toBeNull();
  });

  it('is absent when there is no version and when a version attributes nothing', () => {
    expect(provenanceOf(null)).toBeNull();
    expect(
      provenanceOf({ version: 1, createdBy: undefined, createdAt: undefined } as EntityMetaVersion)
    ).toBeNull();
  });

  it('drops a non-finite confidence rather than rendering it', () => {
    expect(provenanceOf(version({ confidence: Number.NaN }))?.confidence).toBeNull();
  });
});

/**
 * Correction 7: the asset panel's `authorLabel` reads snake_case, which is the
 * ASSET route's wire shape. The entity route is camelCased by `json_response`, so
 * these rows would all read "unknown" if that function had been copied.
 */
describe('versionAuthorLabel', () => {
  const labels = { unknownLabel: 'UNKNOWN', runLabel: (ref: string) => `run ${ref}` };

  it('reads the camelCase model id and run id the entity route sends', () => {
    expect(
      versionAuthorLabel(
        version({
          provenance: {
            origin: 'pipeline',
            actor: { kind: 'pipeline', id: 'p' },
            derivedFrom: [],
            writtenAt: 't',
            contributions: [
              {
                role: 'r',
                invocationId: 'i-yolo-v8',
                assurance: 'asserted',
                model: {
                  kind: 'model',
                  id: 'yolo-v8',
                  coordinate: 'prov/yolo-v8',
                  nameAtWrite: 'yolo-v8',
                },
              },
            ],
          },
          createdByRunId: 'nr-runx11112222',
        }),
        labels
      )
    ).toBe('yolo-v8 · run 11112222');
  });

  it('ignores a snake_case payload, which is the ASSET route shape and not this one', () => {
    const snake = {
      version: 3,
      model_id: 'yolo-v8',
      created_by: 'user-2',
    } as unknown as EntityMetaVersion;
    expect(versionAuthorLabel(snake, labels)).toBe('UNKNOWN');
  });

  it('names the user for a human write and falls back only when nothing is recorded', () => {
    expect(versionAuthorLabel(version({ createdBy: 'user-2' }), labels)).toBe('user-2');
    expect(versionAuthorLabel({ version: 5 } as EntityMetaVersion, labels)).toBe('UNKNOWN');
  });
});

// Key art

describe('keyArtWriteField', () => {
  it('prefers the header binding, then the Presentation Block field', () => {
    expect(keyArtWriteField('posterImage', 'stillFrame')).toBe('posterImage');
    expect(keyArtWriteField(undefined, 'stillFrame')).toBe('stillFrame');
    expect(keyArtWriteField('  spaced  ', undefined)).toBe('spaced');
  });

  /**
   * `null` is the disabled-with-reason signal. `resolveThumbnail`'s third arm
   * (`entity.thumbnail`) is deliberately NOT a write target: the detail endpoint
   * emits no such field, so writing there would invent a backend field.
   */
  it('is null when neither pointer is configured, and never falls back to "thumbnail"', () => {
    expect(keyArtWriteField(undefined, undefined)).toBeNull();
    expect(keyArtWriteField('', '   ')).toBeNull();
    expect(keyArtWriteField(undefined, undefined)).not.toBe('thumbnail');
  });
});

/**
 * The write TARGET, which is where a review landed: the metadata route's
 * top-level keys are NAMESPACES, so a key-art write has to name the type's schema
 * and put the field inside it. A target carrying only a field is the flat body that
 * made a presentation field name into a namespace (review).
 */
describe('keyArtWriteTarget', () => {
  it('qualifies the field with the type schema id, so the write names a real namespace', () => {
    expect(keyArtWriteTarget('posterImage', 'stillFrame', 'sch-episode')).toEqual({
      namespace: 'sch-episode',
      field: 'posterImage',
    });
    // The Block's field when no header binding shadows it, and both halves trimmed.
    expect(keyArtWriteTarget(undefined, '  stillFrame ', '  sch-episode  ')).toEqual({
      namespace: 'sch-episode',
      field: 'stillFrame',
    });
  });

  /**
   * Both halves are required, and BOTH absences are the disabled-with-reason signal
   * — never a guessed namespace. An ungoverned type has no schema to write into, and
   * inventing one would be the same class of mistake as the flat body: naming a
   * namespace nothing grants.
   */
  it('is null when the type names no field, and null when the type has no schema', () => {
    expect(keyArtWriteTarget(undefined, undefined, 'sch-episode')).toBeNull();
    expect(keyArtWriteTarget('posterImage', undefined, null)).toBeNull();
    expect(keyArtWriteTarget('posterImage', undefined, '   ')).toBeNull();
    expect(keyArtWriteTarget('posterImage', undefined, undefined)).toBeNull();
    // Neither half is ever defaulted from the other.
    expect(keyArtWriteTarget('posterImage', undefined, 'posterImage')).toEqual({
      namespace: 'posterImage',
      field: 'posterImage',
    });
  });
});

// The two-key gate (plus the precondition that is neither key)

describe('isFieldEditAffordanceOffered', () => {
  /** A permissive resolver, so every `false` below comes from the gate itself. */
  const permit = () => true;

  it('offers the affordance only when the author toggle, a namespace and the token all hold', () => {
    const base = { namespace: 'sch-episode', typeToken: 'episode', field: 'synopsis' };
    expect(
      isFieldEditAffordanceOffered({ ...base, authorEnabled: true, isFieldEditable: permit })
    ).toBe(true);
    // Key 1 off — the author never turned editing on.
    expect(
      isFieldEditAffordanceOffered({ ...base, authorEnabled: false, isFieldEditable: permit })
    ).toBe(false);
    // No namespace: a loose field group has none, so the contract carries no grant.
    expect(
      isFieldEditAffordanceOffered({
        ...base,
        namespace: null,
        authorEnabled: true,
        isFieldEditable: permit,
      })
    ).toBe(false);
  });

  /**
   * The precondition. With an empty token,
   * `isFieldEditable` cannot reach `resolvableTypes[token].keys[field]` at all and
   * silently degrades to the namespace grant — so a permissive grant would offer the
   * ✎ over a value whose own `editable` flag has not been read. The resolver here
   * says yes to everything, which is what makes the `false` load-bearing.
   */
  it('defers the affordance while the entity type token is still unknown', () => {
    expect(
      isFieldEditAffordanceOffered({
        authorEnabled: true,
        namespace: 'sch-episode',
        typeToken: '',
        field: 'synopsis',
        isFieldEditable: permit,
      })
    ).toBe(false);
  });

  /** And it never computes editability itself — the resolver's answer is final. */
  it('returns the resolver verdict rather than deciding editability itself', () => {
    const calls: Array<[string, string, string]> = [];
    const deny = (typeToken: string, namespace: string, field: string) => {
      calls.push([typeToken, namespace, field]);
      return false;
    };
    expect(
      isFieldEditAffordanceOffered({
        authorEnabled: true,
        namespace: 'sch-episode',
        typeToken: 'episode',
        field: 'synopsis',
        isFieldEditable: deny,
      })
    ).toBe(false);
    expect(calls).toEqual([['episode', 'sch-episode', 'synopsis']]);
  });
});

describe("splitLooseEntries — an uncurated group follows the entity type's settings", () => {
  const entries = [
    ['orgType', 'company'],
    ['webClassification', 'organization'],
    ['website', 'https://example.test'],
    ['externalIds', { wikidata: 'Q1' }],
  ] as const;
  const keys = (list: ReadonlyArray<readonly [string, unknown]>) => list.map(([key]) => key);

  it('leaves the entries alone when the type sets nothing', () => {
    const { shown, more } = splitLooseEntries(entries, []);
    expect(keys(shown)).toEqual(['orgType', 'webClassification', 'website', 'externalIds']);
    expect(more).toEqual([]);
  });

  it('puts the more fields behind the pill and keeps every other value shown', () => {
    const { shown, more } = splitLooseEntries(entries, [
      { name: 'externalIds', show: 'more' },
      { name: 'orgType', show: 'more' },
    ]);
    // A value the block does not name (webClassification) is ordinary content here.
    expect(keys(shown)).toEqual(['webClassification', 'website']);
    expect(keys(more)).toEqual(['externalIds', 'orgType']);
  });

  it('drops a hidden field and never governs an unnamed value', () => {
    const { shown, more } = splitLooseEntries(entries, [{ name: 'externalIds', show: 'hidden' }]);
    expect(keys(shown)).toEqual(['orgType', 'webClassification', 'website']);
    expect(more).toEqual([]);
  });

  it('puts ordered fields first, in the saved order, and the rest after in their own order', () => {
    const { shown, more } = splitLooseEntries(entries, [
      { name: 'website', show: 'card' },
      { name: 'notOnThisEntity', show: 'card' },
      { name: 'externalIds', show: 'more' },
      { name: 'orgType', show: 'card' },
    ]);
    expect(keys(shown)).toEqual(['website', 'orgType', 'webClassification']);
    expect(keys(more)).toEqual(['externalIds']);
  });
});

describe('versionAuthorLabel: a human author', () => {
  const human = { version: 1, createdBy: 'user-9' } as EntityMetaVersion;

  it('names the person through the caller, never as their id', () => {
    const label = versionAuthorLabel(human, {
      unknownLabel: 'unknown',
      personLabel: (id) => (id === 'user-9' ? 'Maria Ruiz' : 'A person'),
    });
    expect(label).toBe('Maria Ruiz');
  });

  it('does not ask for a person on a workflow version', () => {
    const personLabel = vi.fn(() => 'never');
    const label = versionAuthorLabel(
      { version: 1, createdBy: 'run-1', createdByRunId: 'run-12345678' } as EntityMetaVersion,
      { unknownLabel: 'unknown', personLabel }
    );
    expect(personLabel).not.toHaveBeenCalled();
    expect(label).toContain('12345678');
  });

  it('says unknown when nobody is recorded', () => {
    const label = versionAuthorLabel({ version: 1 } as EntityMetaVersion, {
      unknownLabel: 'unknown',
      personLabel: () => 'never',
    });
    expect(label).toBe('unknown');
  });
});
