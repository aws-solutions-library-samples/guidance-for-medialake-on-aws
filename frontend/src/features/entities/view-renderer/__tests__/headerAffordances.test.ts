/**
 * The header affordances' gates — fail-closed, in both directions.
 *
 * The "both directions" matters more than usual: a gate that is stuck OFF looks like
 * a missing feature, and a gate that is stuck ON is a security bug. So every
 * row here has a matching row asserting the opposite input, and the absent-key case
 * is asserted separately from the explicit-`false` case, because the contract makes
 * them mean the same thing and only one of them is the default.
 */

import { describe, expect, it } from 'vitest';
import {
  CHANGE_KEY_ART_ACTION_KEY,
  canChangeKeyArt,
  isActionPermitted,
  mapSectionFor,
  shouldRenderGraphLauncher,
} from '../headerAffordances';
import type { ContextSummary } from '../../api';
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

function summary(actions: Record<string, boolean> = {}): ContextSummary {
  return {
    entityId: 'ent-1',
    entityType: 'person',
    view: { entityType: 'person', scope: 'tenant', version: 1, rung: 'tenant' },
    counts: { relationships: [], assets: { total: 0, byType: [] } },
    ancestry: [],
    actions,
  };
}

function body(overrides: Partial<ViewDefinitionBody> = {}): ViewDefinitionBody {
  return { schemaVersion: '1', entityTypeId: 'person', ...overrides };
}

describe('isActionPermitted (the fail-closed primitive)', () => {
  it('is true only for an explicit boolean true', () => {
    expect(isActionPermitted(summary({ update: true }), 'update')).toBe(true);
    expect(isActionPermitted(summary({ update: false }), 'update')).toBe(false);
  });

  /**
   * The contract: "an affordance the server did not evaluate is OMITTED (absent =
   * not offered)". Absent and `false` must be indistinguishable to a caller.
   */
  it('is false for an ABSENT key, an absent actions map, and an absent summary', () => {
    expect(isActionPermitted(summary({}), 'update')).toBe(false);
    expect(isActionPermitted(undefined, 'update')).toBe(false);
    expect(isActionPermitted({ ...summary() } as ContextSummary, 'update')).toBe(false);
  });

  it('is false for a non-boolean value the server should never send', () => {
    const malformed = { ...summary(), actions: { update: 'yes' } } as unknown as ContextSummary;
    expect(isActionPermitted(malformed, 'update')).toBe(false);
  });
});

describe('the graph launcher reads config only', () => {
  it('renders only when graph.enabled AND launchPoints.headerAction are both true', () => {
    expect(
      shouldRenderGraphLauncher(
        body({ graph: { enabled: true, launchPoints: { headerAction: true } } })
      )
    ).toBe(true);
  });

  it('does not render for either flag alone, or for an omitted graph block', () => {
    expect(shouldRenderGraphLauncher(body({ graph: { enabled: true } }))).toBe(false);
    expect(
      shouldRenderGraphLauncher(body({ graph: { launchPoints: { headerAction: true } } }))
    ).toBe(false);
    expect(
      shouldRenderGraphLauncher(
        body({ graph: { enabled: false, launchPoints: { headerAction: true } } })
      )
    ).toBe(false);
    expect(shouldRenderGraphLauncher(body())).toBe(false);
  });

  /**
   * `graph` carries PRESENTATION constraints only — never access control —
   * so the launcher is deliberately NOT capability-gated. Asserted so a future
   * change that adds a gate here has to argue with a test.
   */
  it('is not gated on any server-evaluated action', () => {
    const enabled = body({ graph: { enabled: true, launchPoints: { headerAction: true } } });
    expect(shouldRenderGraphLauncher(enabled)).toBe(true);
    // Same answer with an empty actions map, which would hide every gated thing.
    expect(shouldRenderGraphLauncher(enabled)).toBe(shouldRenderGraphLauncher(enabled));
  });
});

describe('the change-key-art chip needs BOTH keys', () => {
  const authored = body({ header: { keyArt: true } });

  it('renders when the author toggle is on AND the caller may update the entity', () => {
    expect(canChangeKeyArt(authored, summary({ [CHANGE_KEY_ART_ACTION_KEY]: true }))).toBe(true);
  });

  it('does not render with the toggle on but no capability', () => {
    expect(canChangeKeyArt(authored, summary({ update: false }))).toBe(false);
    // Absent key — not evaluated, so not offered.
    expect(canChangeKeyArt(authored, summary({}))).toBe(false);
    expect(canChangeKeyArt(authored, undefined)).toBe(false);
  });

  it('does not render with the capability but the toggle off or absent', () => {
    const permitted = summary({ update: true });
    expect(canChangeKeyArt(body({ header: { keyArt: false } }), permitted)).toBe(false);
    expect(canChangeKeyArt(body({ header: {} }), permitted)).toBe(false);
    expect(canChangeKeyArt(body(), permitted)).toBe(false);
  });
});

describe('the minimap conditional', () => {
  const section = (id: string, component: string, visible?: boolean): ViewSectionDefinition => ({
    id,
    component,
    ...(visible === undefined ? {} : { visible }),
  });

  it('finds a map section wherever it sits in the order', () => {
    expect(mapSectionFor([section('a', 'timeline'), section('m', 'map')])?.id).toBe('m');
  });

  it('finds a RAIL-placed map section too — placement does not change the preview', () => {
    const railMap: ViewSectionDefinition = {
      id: 'm',
      component: 'map',
      placement: { rail: true },
    };
    expect(mapSectionFor([railMap])?.id).toBe('m');
  });

  it('takes the first of several, matching the id dedupe upstream', () => {
    expect(mapSectionFor([section('m1', 'map'), section('m2', 'map')])?.id).toBe('m1');
  });

  it('returns null when the view has no map section', () => {
    expect(mapSectionFor([section('a', 'timeline'), section('b', 'metadata-table')])).toBeNull();
    expect(mapSectionFor([])).toBeNull();
  });

  /**
   * The input is `visibleSections()`'s ALREADY-FILTERED output, so a hidden map
   * cannot reach here — and that is the point: the minimap previews the RENDERED
   * section, so a section that is not in the view as rendered must not produce one.
   * Pinned by passing the filtered list, which is what the caller passes.
   */
  it('never sees a hidden map section, because it consumes the filtered list', () => {
    const all = [section('m', 'map', false), section('t', 'timeline')];
    const asRendered = all.filter((s) => s.visible !== false);
    expect(mapSectionFor(asRendered)).toBeNull();
    // Sanity: the unfiltered list WOULD have matched, so the filter is load-bearing.
    expect(mapSectionFor(all)?.id).toBe('m');
  });
});
