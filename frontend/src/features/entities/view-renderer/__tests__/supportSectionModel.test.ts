/**
 * The support sections' pure model — no DOM, no router, no provider.
 *
 * What is worth pinning here rather than through the DOM: the date classification and
 * its refusals, the marker ORDER and POSITIONS, the per-row omission, the object-aware
 * geo resolver (and the fact that the existing resolver cannot serve it), the two geo
 * sources' precedence, and the two flags whose JSON-Schema defaults nothing applies.
 *
 * Every one-shot-warning row calls `resetSupportSectionWarnings()` in `beforeEach`: the
 * dedupe set is module-level, so a set that outlived a test would make the second test
 * asserting "exactly one warning" see zero.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

import { humanizeFieldName } from '../../components/entity-metadata-model';
import { resolveBinding } from '../headerBindings';
import {
  COORDINATE_PRECISION,
  GEO_FIELD_TYPES,
  MAP_ZOOM,
  TIMELINE_ANATOMY,
  TIMELINE_SCALE_INSET_PCT,
  TIMELINE_SINGLE_MARKER_PCT,
  boundFieldNames,
  clampZoom,
  classifyTimeValue,
  formatCoordinates,
  geoLines,
  geoPointOf,
  helpTextOf,
  isGraphLauncherEnabled,
  isGraphLauncherEnabledFor,
  localCalendarDate,
  resetSupportSectionWarnings,
  resolveObjectBinding,
  timelineMarkers,
} from '../support/supportSectionModel';
import type { Entity } from '../../types';
import type { ViewSectionDefinition } from '../types';

// Fixtures

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    entityId: 'ent-1',
    entityTypeId: 'location',
    name: 'Stage A',
    status: 'active',
    metadata: {},
    ...overrides,
  } as Entity;
}

function section(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return { id: 'sec', component: 'timeline', ...overrides };
}

/** Every field is geo — the "capabilities said yes" arm. */
const ALL_GEO = () => true;
/** No field is geo — the "capabilities said no" arm, and the legacy fallback's gate. */
const NO_GEO = () => false;

beforeEach(() => {
  vi.clearAllMocks();
  resetSupportSectionWarnings();
});

// boundFieldNames

describe('boundFieldNames', () => {
  it('keeps authored order, trims, drops blanks/non-strings and de-duplicates', () => {
    expect(
      boundFieldNames(
        section({ bindings: { fields: [' b ', 'a', 'b', '', 7, null, 'c'] } as never })
      )
    ).toEqual(['b', 'a', 'c']);
  });

  it('is empty for a section with no fields binding at all', () => {
    expect(boundFieldNames(section())).toEqual([]);
    expect(boundFieldNames(section({ bindings: { namespace: 'core' } }))).toEqual([]);
    // A non-array `fields` is the same miss, not a crash.
    expect(boundFieldNames(section({ bindings: { fields: 'birthDate' } }))).toEqual([]);
  });
});

// classifyTimeValue

describe('classifyTimeValue', () => {
  it('accepts an ISO date as a `date`', () => {
    expect(classifyTimeValue('2024-05-01')).toEqual({
      kind: 'date',
      iso: '2024-05-01',
      timestamp: Date.parse('2024-05-01'),
    });
  });

  it('accepts an ISO datetime as a `datetime`, with Z, an offset, or a space separator', () => {
    for (const value of ['2024-05-01T09:30:00Z', '2024-05-01T09:30:00+02:00', '2024-05-01 09:30']) {
      expect(classifyTimeValue(value)?.kind, value).toBe('datetime');
    }
  });

  /**
   * A bare year is REFUSED, and this is the row that keeps it refused.
   *
   * It is a span, not a point — placing it at January 1 fabricates a day the payload
   * never stated — and it is the exact value `formatDate` mis-renders (a known
   * timezone bug), so accepting it here would reintroduce that on a mono date line.
   */
  it('refuses a bare year', () => {
    expect(classifyTimeValue('2024')).toBeNull();
  });

  it('refuses a date RANGE: two instants are not a point on this scale', () => {
    expect(classifyTimeValue('2024-01-01/2024-06-01')).toBeNull();
    expect(classifyTimeValue('2024\u20132025')).toBeNull();
  });

  it('refuses an ISO-SHAPED string that is not a real date', () => {
    // `classifyEdgeValue` calls this a `date` on shape; `Date.parse` says NaN, and NaN
    // is not a position on a scale.
    expect(classifyTimeValue('2024-13-45')).toBeNull();
  });

  it('refuses non-dates and non-strings', () => {
    for (const value of ['sometime', 'Director', '', '   ', null, undefined]) {
      expect(classifyTimeValue(value as never), String(value)).toBeNull();
    }
  });
});

// localCalendarDate — the timezone fix the design did not anticipate

describe('localCalendarDate', () => {
  /**
   * The load-bearing row for the date-only timezone shift.
   *
   * `formatDate` is `Intl.format(new Date(value))`, and `new Date('2024-05-01')` is
   * midnight **UTC** formatted **locally** — so a date-only marker read "Apr 30, 2024"
   * in every negative-offset zone, a day the payload never stated. This asserts the
   * LOCAL components, which states the intent unconditionally.
   *
   * **Recorded limit:** `vitest.config.ts` pins no `TZ`, so a runner in UTC cannot tell
   * `localCalendarDate` apart from `new Date(iso)` — the two agree there. This repo's
   * runner is `America/Los_Angeles`, where the mutation is caught.
   */
  it('builds the STATED calendar day at LOCAL midnight, not the UTC instant', () => {
    const parsed = localCalendarDate('2024-05-01');
    expect(parsed).not.toBeNull();
    expect([parsed!.getFullYear(), parsed!.getMonth(), parsed!.getDate()]).toEqual([2024, 4, 1]);
    expect(parsed!.getTime()).toBe(new Date(2024, 4, 1).getTime());
  });

  it('reads the date part out of a datetime and ignores everything unparseable', () => {
    expect(localCalendarDate('2024-05-01T23:30:00Z')?.getDate()).toBe(1);
    expect(localCalendarDate('2024')).toBeNull();
    expect(localCalendarDate('nope')).toBeNull();
  });
});

// timelineMarkers

describe('timelineMarkers', () => {
  const dated = (fields: string[]) => section({ bindings: { fields } });

  it('reports an UNBOUND section rather than an empty one', () => {
    const scale = timelineMarkers(section(), entity(), humanizeFieldName);
    expect(scale.boundCount).toBe(0);
    expect(scale.markers).toEqual([]);
    expect(scale.dropped).toEqual([]);
  });

  it('orders markers by TIMESTAMP, not by authored order, and humanizes the label', () => {
    const scale = timelineMarkers(
      dated(['closedOn', 'openedOn']),
      entity({ metadata: { closedOn: '2024-09-01', openedOn: '2020-01-15' } }),
      humanizeFieldName
    );
    expect(scale.markers.map((marker) => marker.field)).toEqual(['openedOn', 'closedOn']);
    expect(scale.markers.map((marker) => marker.label)).toEqual(['Opened on', 'Closed on']);
  });

  it('breaks a timestamp TIE by authored order, so the same definition always agrees with itself', () => {
    const same = { b: '2024-05-01', a: '2024-05-01' };
    expect(
      timelineMarkers(dated(['b', 'a']), entity({ metadata: same }), humanizeFieldName).markers.map(
        (marker) => marker.field
      )
    ).toEqual(['b', 'a']);
    expect(
      timelineMarkers(dated(['a', 'b']), entity({ metadata: same }), humanizeFieldName).markers.map(
        (marker) => marker.field
      )
    ).toEqual(['a', 'b']);
  });

  it('spans min to max, inset at both ends, with the midpoint interpolated', () => {
    // 2020-01-01, 2021-01-01, 2022-01-01 — the middle value is not exactly halfway (a
    // leap year), so the interpolation is doing arithmetic rather than picking a third.
    const scale = timelineMarkers(
      dated(['first', 'middle', 'last']),
      entity({ metadata: { first: '2020-01-01', middle: '2021-01-01', last: '2022-01-01' } }),
      humanizeFieldName
    );
    const positions = scale.markers.map((marker) => marker.position);
    expect(positions[0]).toBe(TIMELINE_SCALE_INSET_PCT);
    expect(positions[2]).toBe(100 - TIMELINE_SCALE_INSET_PCT);
    expect(positions[1]).toBeGreaterThan(positions[0]);
    expect(positions[1]).toBeLessThan(positions[2]);
    // Derived from the timestamps, not from the index: an index-based implementation
    // would put the middle marker at exactly 50.
    const track = 100 - TIMELINE_SCALE_INSET_PCT * 2;
    const expected =
      TIMELINE_SCALE_INSET_PCT +
      ((Date.parse('2021-01-01') - Date.parse('2020-01-01')) /
        (Date.parse('2022-01-01') - Date.parse('2020-01-01'))) *
        track;
    expect(positions[1]).toBeCloseTo(expected, 6);
    expect(positions[1]).not.toBeCloseTo(TIMELINE_SINGLE_MARKER_PCT, 3);
  });

  it('centres a single marker, and centres ALL of them when there is no span', () => {
    expect(
      timelineMarkers(
        dated(['only']),
        entity({ metadata: { only: '2024-05-01' } }),
        humanizeFieldName
      ).markers[0].position
    ).toBe(TIMELINE_SINGLE_MARKER_PCT);
    // Equal timestamps have a zero span — a naive `(t - min) / span` is NaN, which is
    // not a position.
    const flat = timelineMarkers(
      dated(['a', 'b']),
      entity({ metadata: { a: '2024-05-01', b: '2024-05-01' } }),
      humanizeFieldName
    );
    expect(flat.markers.map((marker) => marker.position)).toEqual([
      TIMELINE_SINGLE_MARKER_PCT,
      TIMELINE_SINGLE_MARKER_PCT,
    ]);
  });

  /**
   * The AC's "malformed values omit per row", with BOTH halves in one fixture: the
   * survivors and the absentee. A row asserting only the absence would pass on an
   * implementation that dropped the whole section.
   */
  it('omits a malformed value per row and KEEPS the others', () => {
    const scale = timelineMarkers(
      dated(['openedOn', 'mood', 'closedOn']),
      entity({ metadata: { openedOn: '2020-01-15', mood: 'sometime', closedOn: '2024-09-01' } }),
      humanizeFieldName
    );
    expect(scale.markers.map((marker) => marker.field)).toEqual(['openedOn', 'closedOn']);
    expect(scale.dropped).toEqual([{ field: 'mood', reason: 'not-a-date', value: 'sometime' }]);
    expect(scale.boundCount).toBe(3);
  });

  it('omits an UNRESOLVABLE binding with its own reason', () => {
    const scale = timelineMarkers(
      dated(['openedOn', 'absent']),
      entity({ metadata: { openedOn: '2020-01-15' } }),
      humanizeFieldName
    );
    expect(scale.markers).toHaveLength(1);
    expect(scale.dropped).toEqual([{ field: 'absent', reason: 'unresolvable', value: null }]);
  });

  it('warns exactly ONCE per section, naming every dropped field and the owed upstream gate', () => {
    const target = dated(['a', 'b', 'ok']);
    const subject = entity({ metadata: { a: 'sometime', b: '2024', ok: '2020-01-15' } });
    timelineMarkers(target, subject, humanizeFieldName);
    timelineMarkers(target, subject, humanizeFieldName);
    timelineMarkers(target, subject, humanizeFieldName);
    expect(mockLogger.warn).toHaveBeenCalledTimes(1);
    const [, payload] = mockLogger.warn.mock.calls[0];
    expect(payload).toMatchObject({
      sectionId: 'sec',
      dropped: [
        { field: 'a', reason: 'not-a-date' },
        { field: 'b', reason: 'not-a-date' },
      ],
    });
    // The AC's "non-date bindings fail validation upstream" names a validator that does
    // not exist, so this log is the only signal and it says so.
    expect(String((payload as Record<string, unknown>).upstreamValidator)).toContain('3.2');
  });

  /**
   * The dedupe key carries the REASON, so two different diagnoses of the same fields
   * cannot suppress each other.
   *
   * `reported` is module-level, so it outlives a component and a route: two entities of
   * the same type visiting the same authored section — one whose fields are unset, one
   * whose fields hold garbage — is the ordinary way this happens. With a field-only key
   * whichever fired first silenced the other permanently, and the survivor named the
   * wrong reason for the one authoring mistake this log exists to diagnose.
   */
  it('keys the one-shot report on the REASON as well as the fields, so two diagnoses both land', () => {
    const target = dated(['a', 'b']);
    // Same section, same field set, two different reasons.
    timelineMarkers(target, entity({ metadata: {} }), humanizeFieldName);
    timelineMarkers(
      target,
      entity({ metadata: { a: 'sometime', b: 'whenever' } }),
      humanizeFieldName
    );
    // …and each of them still reports only once.
    timelineMarkers(target, entity({ metadata: {} }), humanizeFieldName);

    const reasons = mockLogger.warn.mock.calls.map(([, payload]) =>
      (payload as { dropped: Array<{ reason: string }> }).dropped.map((entry) => entry.reason)
    );
    expect(reasons).toEqual([
      ['unresolvable', 'unresolvable'],
      ['not-a-date', 'not-a-date'],
    ]);
  });

  /**
   * the design system's anatomy is arithmetic, so it is pinned as arithmetic: the glyph's centre
   * sits on the track's centre, derived from the two dimensions rather than pasted.
   *
   * `DESIGN.md:234` states the two numbers ("5px track … 13px ring markers") and the
   * mockup pins the offset (`.tlmk { top:-4.5px }` against a 5px `.tlbar`). A row on the
   * offset ALONE would go green if either dimension changed underneath it.
   */
  it('centres the ring glyph on the track by DERIVING the offset from both dimensions', () => {
    expect(TIMELINE_ANATOMY.trackPx).toBe(5);
    expect(TIMELINE_ANATOMY.glyphPx).toBe(13);
    expect(TIMELINE_ANATOMY.glyphTopPx + TIMELINE_ANATOMY.glyphPx / 2).toBeCloseTo(
      TIMELINE_ANATOMY.trackPx / 2,
      6
    );
    // A glyph wider than the track hangs above it — the sign is part of the claim.
    expect(TIMELINE_ANATOMY.glyphTopPx).toBeLessThan(0);
  });

  it('resolves through the EXISTING four-arm resolver, including a namespace-qualified value', () => {
    const scale = timelineMarkers(
      dated(['birthDate', 'sch-person.diedOn']),
      entity({ metadata: { 'sch-person': { birthDate: '1815-12-10', diedOn: '1852-11-27' } } }),
      humanizeFieldName
    );
    // The bare name came from the sorted namespace SCAN, the dotted one from arm 3 —
    // neither is a fifth resolution order invented here.
    expect(scale.markers.map((marker) => marker.iso)).toEqual(['1815-12-10', '1852-11-27']);
  });
});

// resolveObjectBinding — and why `resolveBinding` cannot serve the map

describe('resolveObjectBinding', () => {
  /**
   * The reason this function exists at all, stated as a row.
   *
   * `coerceBindingValue` returns `null` for every object on purpose, so the feature's
   * one resolver is structurally unable to surface a `geoPoint` — which IS an object in
   * the compiled contract.
   */
  it('surfaces an object where `resolveBinding` returns null for the same path', () => {
    const subject = entity({ metadata: { geo: { lat: 51.5, lon: -0.12 } } });
    expect(resolveBinding(subject, 'geo')).toBeNull();
    expect(resolveObjectBinding(subject, 'geo')).toEqual({ lat: 51.5, lon: -0.12 });
  });

  it('walks the same four arms in the same order', () => {
    // 1. a top-level Entity field
    expect(
      resolveObjectBinding(entity({ metadata: { a: { lat: 1, lon: 2 } } } as never), 'metadata')
    ).toEqual({ a: { lat: 1, lon: 2 } });
    // 2. a flat metadata value
    expect(
      resolveObjectBinding(entity({ metadata: { spot: { lat: 1, lon: 2 } } }), 'spot')
    ).toEqual({ lat: 1, lon: 2 });
    // 3. a dotted namespace.field pointer
    expect(
      resolveObjectBinding(
        entity({ metadata: { 'sch-loc': { spot: { lat: 3, lon: 4 } } } }),
        'sch-loc.spot'
      )
    ).toEqual({ lat: 3, lon: 4 });
    // 4. a sort()-ordered scan of the namespace payloads — `sch-a` before `sch-b`,
    //    exactly like the backend's `for namespace in sorted(metadata)`.
    expect(
      resolveObjectBinding(
        entity({
          metadata: {
            'sch-b': { spot: { lat: 9, lon: 9 } },
            'sch-a': { spot: { lat: 5, lon: 6 } },
          },
        }),
        'spot'
      )
    ).toEqual({ lat: 5, lon: 6 });
  });

  it('treats an array as absent rather than as a field map, and misses safely', () => {
    expect(resolveObjectBinding(entity({ metadata: { spot: [{ lat: 1 }] } }), 'spot')).toBeNull();
    expect(resolveObjectBinding(entity({ metadata: { spot: 'here' } }), 'spot')).toBeNull();
    expect(resolveObjectBinding(undefined, 'spot')).toBeNull();
    expect(resolveObjectBinding(entity(), '')).toBeNull();
  });
});

// geoPointOf

describe('geoPointOf', () => {
  const mapSection = (fields?: string[]) =>
    section({ id: 'map', component: 'map', ...(fields ? { bindings: { fields } } : {}) });

  it('reads a capabilities-typed geoPoint OBJECT and names the field it came from', () => {
    expect(
      geoPointOf(
        mapSection(['coordinate']),
        entity({ metadata: { coordinate: { lat: 51.5072, lon: -0.1276 } } }),
        ALL_GEO
      )
    ).toEqual({ lat: 51.5072, lon: -0.1276, source: 'geoPoint', field: 'coordinate' });
  });

  /**
   * The TYPE gates the ONLY arm. The same payload with the same binding resolves to
   * `null` when capabilities do not classify the field — there is no second arm to fall
   * through to. (The removed legacy string arm used to catch this, which is exactly why
   * a map bound to a non-geo field could never reach its "unbound" state.)
   */
  it('reads a bound field ONLY when the type says it is geo — otherwise there is no point', () => {
    const subject = entity({ metadata: { coordinate: { lat: 51.5, lon: -0.12 } } });
    expect(geoPointOf(mapSection(['coordinate']), subject, ALL_GEO)).toMatchObject({
      source: 'geoPoint',
      field: 'coordinate',
    });
    expect(geoPointOf(mapSection(['coordinate']), subject, NO_GEO)).toBeNull();
  });

  it('accepts `lat`/`lon` — the COMPILED contract names — and nothing else', () => {
    // `latitude`/`longitude` inside the object are NOT the compiled names: the geo arm
    // refuses, reports once, and — with no legacy arm behind it — answers `null`.
    const resolved = geoPointOf(
      mapSection(['coordinate']),
      entity({ metadata: { coordinate: { latitude: 51.5, longitude: -0.12 } } }),
      ALL_GEO
    );
    expect(resolved).toBeNull();
    expect(mockLogger.warn).toHaveBeenCalledTimes(1);
    expect(mockLogger.warn.mock.calls[0][1]).toMatchObject({
      field: 'coordinate',
      keys: ['latitude', 'longitude'],
    });
  });

  it('refuses an out-of-range or non-finite member and reports it once', () => {
    for (const payload of [
      { lat: 91, lon: 0 },
      { lat: 0, lon: 181 },
      { lat: Number.NaN, lon: 0 },
      { lat: true, lon: 0 },
    ]) {
      resetSupportSectionWarnings();
      expect(
        geoPointOf(
          mapSection(['ns.coordinate']),
          entity({ metadata: { ns: { coordinate: payload } } }),
          ALL_GEO
        ),
        JSON.stringify(payload)
      ).toBeNull();
      expect(mockLogger.warn).toHaveBeenCalled();
      mockLogger.warn.mockClear();
    }
  });

  it('walks the bound fields in AUTHORED order, taking the first that is a real point', () => {
    expect(
      geoPointOf(
        mapSection(['broken', 'good']),
        entity({ metadata: { broken: { lat: 999, lon: 0 }, good: { lat: 1, lon: 2 } } }),
        ALL_GEO
      )
    ).toMatchObject({ lat: 1, lon: 2, field: 'good' });
  });

  /**
   * The legacy string convention is GONE. Every spelling
   * it used to accept — `latitude`/`longitude`, `lat`/`lng`, top-level or not — is now
   * just metadata the map does not read. Pinned so the fallback cannot creep back in
   * under a different name.
   */
  it('does NOT read the removed latitude/longitude string convention, in any spelling', () => {
    expect(
      geoPointOf(
        mapSection(),
        entity({ metadata: { latitude: '51.5072', longitude: '-0.1276' } }),
        NO_GEO
      )
    ).toBeNull();
    expect(geoPointOf(mapSection(), entity({ metadata: { lat: 10, lng: 20 } }), NO_GEO)).toBeNull();
    expect(
      geoPointOf(mapSection(), entity({ metadata: { lat: 10, lon: 20 } }), ALL_GEO)
    ).toBeNull();
    expect(geoPointOf(mapSection(), entity(), NO_GEO)).toBeNull();
    expect(geoPointOf(mapSection(), undefined, NO_GEO)).toBeNull();
  });

  it('a geo-typed field beside legacy strings reads the field alone', () => {
    expect(
      geoPointOf(
        mapSection(['coordinate']),
        entity({
          metadata: { coordinate: { lat: 1, lon: 2 }, latitude: '51.5', longitude: '-0.12' },
        }),
        ALL_GEO
      )
    ).toMatchObject({ lat: 1, lon: 2, source: 'geoPoint' });
  });

  it('classifies geo types through a SET, per the spec warning that the vocabulary may grow', () => {
    expect(GEO_FIELD_TYPES.has('geoPoint')).toBe(true);
    expect(GEO_FIELD_TYPES.has('boundingBox')).toBe(false);
  });
});

// geoLines / formatCoordinates

describe('geoLines', () => {
  const mapSection = (fields?: string[]) =>
    section({ id: 'map', component: 'map', ...(fields ? { bindings: { fields } } : {}) });

  it('composes address / coordinates / timezone and reports which source won', () => {
    expect(
      geoLines(
        mapSection(['coordinate']),
        entity({
          metadata: {
            coordinate: { lat: 51.5072, lon: -0.1276 },
            address: '5 Elm Street',
            timezone: 'Europe/London',
          },
        }),
        ALL_GEO
      )
    ).toEqual({
      address: '5 Elm Street',
      coordinates: '51.5072, -0.1276',
      timezone: 'Europe/London',
      source: 'geoPoint',
    });
  });

  it('omits each part independently — partial state, not all-or-nothing', () => {
    expect(geoLines(mapSection(), entity({ metadata: { timeZone: 'UTC' } }), NO_GEO)).toEqual({
      address: null,
      coordinates: null,
      timezone: 'UTC',
      source: null,
    });
  });
});

describe('formatCoordinates', () => {
  it('is ONE formatter, so the rendered line and the copied string cannot differ', () => {
    expect(formatCoordinates({ lat: 51.5072, lon: -0.1276 })).toBe('51.5072, -0.1276');
  });

  it('drops trailing zeros and rounds to the declared precision', () => {
    expect(formatCoordinates({ lat: 51.5, lon: -0.12 })).toBe('51.5, -0.12');
    expect(formatCoordinates({ lat: 1 / 3, lon: -2 / 3 })).toBe('0.333333, -0.666667');
    expect(COORDINATE_PRECISION).toBe(6);
  });
});

// Zoom

describe('clampZoom', () => {
  /**
   * The RANGE, as literals.
   *
   * This row read `MAP_ZOOM.min` on both sides of every assertion, so it could not see
   * the constant and its own docstring disagreeing about the floor — the doc named the
   * providers' `0` and the value has always been `1`. A literal on one side is what
   * makes the numbers a stated fact rather than a tautology.
   */
  it('holds the stated 1…22 range and rounds, so no press leaves the scale', () => {
    expect(MAP_ZOOM).toEqual({ min: 1, max: 22, default: 14 });
    expect(clampZoom(-4)).toBe(1);
    expect(clampZoom(27)).toBe(22);
    expect(clampZoom(14.6)).toBe(15);
    expect(clampZoom(Number.NaN)).toBe(14);
    expect(MAP_ZOOM.default).toBeGreaterThan(MAP_ZOOM.min);
    expect(MAP_ZOOM.default).toBeLessThan(MAP_ZOOM.max);
  });
});

// isGraphLauncherEnabled — both flags, both defaults applied in code

describe('isGraphLauncherEnabled', () => {
  it.each([
    [{ enabled: true, launchPoints: { launcherSection: true } }, true],
    [{ enabled: true, launchPoints: { launcherSection: false } }, false],
    [{ enabled: false, launchPoints: { launcherSection: true } }, false],
    [{ enabled: true }, false],
    [{ launchPoints: { launcherSection: true } }, false],
    [{}, false],
  ])('%o → %s', (graph, expected) => {
    expect(isGraphLauncherEnabled(graph)).toBe(expected);
  });

  /**
   * The trap this function exists for: `default: false` in the schema is an
   * ANNOTATION, and no validator in this stack applies defaults — so an omitting body
   * arrives `undefined`. A `!== false` reading would launch the graph from every
   * definition that never mentioned it.
   */
  it('treats an ABSENT graph block, and an absent launchPoints, as off', () => {
    expect(isGraphLauncherEnabled(undefined)).toBe(false);
    expect(isGraphLauncherEnabled(null)).toBe(false);
    expect(isGraphLauncherEnabledFor(null)).toBe(false);
    expect(isGraphLauncherEnabledFor({ schemaVersion: '1', entityTypeId: 'person' })).toBe(false);
    expect(
      isGraphLauncherEnabledFor({
        schemaVersion: '1',
        entityTypeId: 'person',
        graph: { enabled: true, launchPoints: { launcherSection: true } },
      })
    ).toBe(true);
  });

  it('is INDEPENDENT of the header action: two launch points, one config block', () => {
    expect(isGraphLauncherEnabled({ enabled: true, launchPoints: { headerAction: true } })).toBe(
      false
    );
  });
});

// helpTextOf

describe('helpTextOf', () => {
  const help = (helpText: unknown) =>
    section({ id: 'help', component: 'help-block', helpText: helpText as never });

  it('returns a trimmed title and body', () => {
    expect(helpTextOf(help({ title: '  Read me  ', body: '  Two lines\nhere.  ' }))).toEqual({
      title: 'Read me',
      body: 'Two lines\nhere.',
    });
  });

  it('makes the title optional and never blank', () => {
    expect(helpTextOf(help({ body: 'Body only.' }))).toEqual({ title: null, body: 'Body only.' });
    expect(helpTextOf(help({ title: '   ', body: 'Body only.' }))?.title).toBeNull();
  });

  /**
   * `null` IS the authoring gap. The contract's `if/then` only FORBIDS `helpText` on a
   * non-help-block section; it does not REQUIRE it on a help-block, so a `help-block`
   * with none is structurally valid and reaches the component.
   */
  it('is null for no helpText, a blank body, or a non-string body', () => {
    expect(helpTextOf(help(undefined))).toBeNull();
    expect(helpTextOf(help({ body: '   ' }))).toBeNull();
    expect(helpTextOf(help({ title: 'Only a title' }))).toBeNull();
    expect(helpTextOf(help({ body: 42 }))).toBeNull();
  });
});
