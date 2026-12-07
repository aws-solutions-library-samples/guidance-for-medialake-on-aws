/**
 * The store is where supersession actually takes effect.
 *
 * actionPolicy owns the rules; this asserts `addResponseAction` applies them, so
 * the pending list the panel renders holds one card for the build-a-workflow
 * sequence rather than a stale navigation plus its replacement.
 *
 * Driven through the exported hooks rather than the store instance, which the
 * module keeps private on purpose.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({
  i18n: { t: (key: string) => key },
}));

import { useChatActions, useChatPendingActions } from '../chatStore';
import type { ResponseActionProposal } from '../../types';

function action(
  actionId: string,
  actionType: string,
  payload: Record<string, unknown> = {}
): ResponseActionProposal {
  return {
    actionId,
    actionType: actionType as ResponseActionProposal['actionType'],
    payload,
    summary: actionType,
  };
}

function harness() {
  return renderHook(() => ({
    actions: useChatActions(),
    pending: useChatPendingActions(),
  }));
}

describe('chatStore.addResponseAction — supersession', () => {
  beforeEach(() => {
    const { result } = harness();
    act(() => {
      result.current.actions.clearPendingActions();
    });
  });

  it('collapses "go to canvas" then "canvas with nodes" into one card', () => {
    const { result } = harness();

    act(() => {
      result.current.actions.addResponseAction(
        action('a1', 'navigate', { path: '/workflows/canvas' })
      );
    });
    expect(result.current.pending).toHaveLength(1);

    act(() => {
      result.current.actions.addResponseAction(
        action('a2', 'apply_canvas_change_set', { addNodes: [{ ref: 'n1' }] })
      );
    });

    expect(result.current.pending).toHaveLength(1);
    expect(result.current.pending[0].actionId).toBe('a2');
  });

  it('keeps two incremental change sets — they add different nodes', () => {
    const { result } = harness();

    act(() => {
      result.current.actions.addResponseAction(
        action('a1', 'apply_canvas_change_set', { addNodes: [{ ref: 'n1' }] })
      );
      result.current.actions.addResponseAction(
        action('a2', 'apply_canvas_change_set', { addNodes: [{ ref: 'n2' }] })
      );
    });

    expect(result.current.pending.map((a) => a.actionId)).toEqual(['a1', 'a2']);
  });

  it('keeps only the last of several navigations', () => {
    const { result } = harness();

    act(() => {
      result.current.actions.addResponseAction(action('a1', 'navigate', { path: '/workflows' }));
      result.current.actions.addResponseAction(action('a2', 'navigate', { path: '/assets' }));
    });

    expect(result.current.pending).toHaveLength(1);
    expect(result.current.pending[0].actionId).toBe('a2');
  });

  it('does not disturb a card the user already applied', () => {
    const { result } = harness();

    act(() => {
      result.current.actions.addResponseAction(action('a1', 'navigate', { path: '/assets' }));
      result.current.actions.updateActionOutcome('a1', 'applied');
      result.current.actions.addResponseAction(
        action('a2', 'navigate', { path: '/workflows/canvas' })
      );
    });

    expect(result.current.pending.map((a) => a.actionId)).toEqual(['a1', 'a2']);
    expect(result.current.pending[0].outcome).toBe('applied');
  });

  it('leaves a workflow choice list standing when a navigation arrives', () => {
    const { result } = harness();

    act(() => {
      result.current.actions.addResponseAction(
        action('a1', 'select_workflow', { choices: [{ pipelineId: 'p1' }] })
      );
      result.current.actions.addResponseAction(action('a2', 'navigate', { path: '/assets' }));
    });

    expect(result.current.pending.map((a) => a.actionId)).toEqual(['a1', 'a2']);
  });
});
