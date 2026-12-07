/**
 * Collapsing a refined proposal onto the card it overtakes.
 *
 * Asking the agent to build a workflow produced two cards: "go to the canvas",
 * then "go to the canvas with these nodes". The second does everything the first
 * does, so the pair read as duplicates — and with auto-apply on navigation, the
 * stale one would fire on its own three seconds later and move the page out from
 * under its replacement.
 *
 * The rules are narrow, and the half of this file that matters most is the half
 * asserting what must NOT collapse: incremental change sets are additive, and
 * folding them onto the latest would silently drop nodes the user asked for.
 */
import { describe, it, expect } from 'vitest';

import { navigateTarget, supersedes, withoutSuperseded } from '../actionPolicy';
import type { ResponseActionProposal } from '../types';

function action(
  actionType: string,
  payload: Record<string, unknown> = {},
  overrides: Partial<ResponseActionProposal> = {}
): ResponseActionProposal {
  return {
    actionId: `act-${Math.random().toString(36).slice(2, 8)}`,
    actionType: actionType as ResponseActionProposal['actionType'],
    payload,
    summary: actionType,
    ...overrides,
  };
}

const navTo = (path: string, extra: Record<string, unknown> = {}) =>
  action('navigate', { path, ...extra });

describe('supersedes — one destination', () => {
  it('a later navigation replaces a pending one', () => {
    expect(supersedes(navTo('/workflows/canvas?addNode=x'), navTo('/workflows/canvas'))).toBe(true);
  });

  it('replaces it even when the destination differs — you can only be on one page', () => {
    expect(supersedes(navTo('/assets'), navTo('/workflows'))).toBe(true);
  });

  it('ignores the query string when comparing routes', () => {
    expect(supersedes(navTo('/search?q=b'), navTo('/search?q=a'))).toBe(true);
  });
});

describe('supersedes — a subsuming action beats a bare trip to the same place', () => {
  it('a canvas change set replaces a pending navigation to the canvas', () => {
    expect(supersedes(action('apply_canvas_change_set'), navTo('/workflows/canvas'))).toBe(true);
  });

  it('matches through the /workflows → canvas rewrite the apply handler performs', () => {
    // ChatPanel rewrites a `/workflows` navigate carrying `workflow` to the
    // canvas, so the comparison has to use the real destination.
    expect(
      supersedes(action('apply_canvas_change_set'), navTo('/workflows', { workflow: 'build' }))
    ).toBe(true);
  });

  it('leaves a navigation to an unrelated page alone', () => {
    expect(supersedes(action('apply_canvas_change_set'), navTo('/assets'))).toBe(false);
    expect(supersedes(action('apply_canvas_change_set'), navTo('/workflows/pipelines'))).toBe(
      false
    );
  });

  it('create_workflow and bulk_tag carry their own arrival paths', () => {
    expect(supersedes(action('create_workflow'), navTo('/workflows/canvas'))).toBe(true);
    expect(supersedes(action('bulk_tag'), navTo('/assets'))).toBe(true);
    expect(supersedes(action('bulk_tag'), navTo('/workflows/canvas'))).toBe(false);
  });

  it('an action that navigates nowhere supersedes nothing', () => {
    expect(supersedes(action('save_media_result'), navTo('/workflows/canvas'))).toBe(false);
    expect(supersedes(action('trigger_pipeline'), navTo('/assets'))).toBe(false);
  });
});

describe('supersedes — what must never collapse', () => {
  it('two canvas change sets are additive, not duplicates', () => {
    // The agent is told a single node is a fine incremental change set. Folding
    // these onto the latest would drop nodes the user asked for.
    expect(
      supersedes(
        action('apply_canvas_change_set', { addNodes: [{ ref: 'n2' }] }),
        action('apply_canvas_change_set', { addNodes: [{ ref: 'n1' }] })
      )
    ).toBe(false);
  });

  it('a workflow choice list is a multi-select and is never replaced', () => {
    expect(supersedes(navTo('/workflows/canvas'), action('select_workflow'))).toBe(false);
    expect(supersedes(action('select_workflow'), action('select_workflow'))).toBe(false);
  });

  it('repeated writes and selections stay as separate proposals', () => {
    for (const type of [
      'trigger_pipeline',
      'run_workflow',
      'bulk_tag',
      'save_media_result',
      'update_selection',
      'set_filter',
      'select_rows',
    ]) {
      expect(supersedes(action(type), action(type))).toBe(false);
    }
  });

  it('a card the user already acted on is history, not competition', () => {
    for (const outcome of ['applied', 'dismissed', 'failed'] as const) {
      expect(
        supersedes(navTo('/assets'), action('navigate', { path: '/workflows' }, { outcome }))
      ).toBe(false);
    }
    // ...but a card still pending is fair game.
    expect(
      supersedes(
        navTo('/assets'),
        action('navigate', { path: '/workflows' }, { outcome: 'pending' })
      )
    ).toBe(true);
  });

  it('a navigation with no path resolves to no destination and is left alone', () => {
    expect(supersedes(action('apply_canvas_change_set'), action('navigate', {}))).toBe(false);
  });
});

describe('withoutSuperseded — the list the user sees', () => {
  it('the build-a-workflow sequence collapses to one card', () => {
    // The reported case: navigate to canvas, then the change set that goes there
    // itself.
    let pending: ResponseActionProposal[] = [];
    const first = navTo('/workflows/canvas');
    pending = [...withoutSuperseded(pending, first), first];
    expect(pending).toHaveLength(1);

    const second = action('apply_canvas_change_set', { addNodes: [{ ref: 'n1' }] });
    pending = [...withoutSuperseded(pending, second), second];

    expect(pending).toHaveLength(1);
    expect(pending[0].actionType).toBe('apply_canvas_change_set');
  });

  it('keeps unrelated proposals from the same turn', () => {
    const nav = navTo('/workflows/canvas');
    const save = action('save_media_result');
    const pending = [nav, save];

    const changeSet = action('apply_canvas_change_set');
    const next = [...withoutSuperseded(pending, changeSet), changeSet];

    expect(next.map((a) => a.actionType)).toEqual(['save_media_result', 'apply_canvas_change_set']);
  });

  it('collapses a run of navigations to the last one', () => {
    let pending: ResponseActionProposal[] = [];
    for (const path of ['/workflows', '/workflows/canvas', '/workflows/canvas?addNode=x']) {
      const next = navTo(path);
      pending = [...withoutSuperseded(pending, next), next];
    }

    expect(pending).toHaveLength(1);
    expect(pending[0].payload.path).toBe('/workflows/canvas?addNode=x');
  });

  it('preserves an applied card while replacing the pending one', () => {
    const applied = action('navigate', { path: '/assets' }, { outcome: 'applied' });
    const stillPending = navTo('/workflows');
    const incoming = navTo('/workflows/canvas');

    const next = [...withoutSuperseded([applied, stillPending], incoming), incoming];

    expect(next).toHaveLength(2);
    expect(next[0].outcome).toBe('applied');
    expect(next[1].payload.path).toBe('/workflows/canvas');
  });
});

describe('navigate payloads carry target_path', () => {
  // The registry seeds `navigate` with `{target_path, reason}` and the agent is
  // told so; reading only the legacy `path` key made every real navigation look
  // like one with no destination, so no subsuming action ever replaced it.
  const navToTarget = (target_path: string) => action('navigate', { target_path });

  it('a subsuming action replaces a pending navigation named by target_path', () => {
    expect(supersedes(action('bulk_tag'), navToTarget('/assets'))).toBe(true);
    expect(supersedes(action('apply_canvas_change_set'), navToTarget('/workflows/canvas'))).toBe(
      true
    );
    expect(supersedes(action('bulk_tag'), navToTarget('/workflows/canvas'))).toBe(false);
  });

  it('compares a target_path without a leading slash as the app route it names', () => {
    expect(supersedes(action('bulk_tag'), navToTarget('assets'))).toBe(true);
  });
});

describe('navigateTarget', () => {
  it('reads target_path, then the legacy path key', () => {
    expect(navigateTarget({ target_path: '/assets/abc' })).toBe('/assets/abc');
    expect(navigateTarget({ path: '/assets/abc' })).toBe('/assets/abc');
    expect(navigateTarget({ target_path: '/assets/a', path: '/assets/b' })).toBe('/assets/a');
  });

  it('makes a path app-absolute', () => {
    expect(navigateTarget({ target_path: 'assets/abc' })).toBe('/assets/abc');
    expect(navigateTarget({ target_path: '  /search?q=x ' })).toBe('/search?q=x');
  });

  it('keeps a same-origin URL as its path and refuses another origin', () => {
    expect(navigateTarget({ target_path: `${window.location.origin}/assets/abc?t=4` })).toBe(
      '/assets/abc?t=4'
    );
    expect(navigateTarget({ target_path: 'https://example.com/assets/abc' })).toBeNull();
    expect(navigateTarget({ target_path: '//example.com/assets/abc' })).toBeNull();
    expect(navigateTarget({ target_path: 'javascript:alert(1)' })).toBeNull();
  });

  it('has no destination without a non-empty string', () => {
    expect(navigateTarget({})).toBeNull();
    expect(navigateTarget({ target_path: '' })).toBeNull();
    expect(navigateTarget({ target_path: 42 })).toBeNull();
    expect(navigateTarget(undefined)).toBeNull();
  });
});
