/**
 * Canvas density — the one lever that makes a large pipeline fit.
 *
 * Tested through the store and the controls strip rather than the full node
 * face: the face has a dozen data dependencies (React Flow context, catalog
 * queries, execution overlays), and what this feature owns is the preference
 * and the toggle. The three `!compact` gates in AINode read that preference.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ReactFlowProvider } from '@xyflow/react';
import { CanvasControls } from '../components/CanvasControls';
import { getCanvasDensity, useCanvasPreferencesActions } from '../store/canvasPreferencesStore';
import { renderHook, act } from '@testing-library/react';

beforeEach(() => {
  localStorage.clear();
  const { result } = renderHook(() => useCanvasPreferencesActions());
  act(() => result.current.setDensity('comfortable'));
});

describe('canvas density preference', () => {
  it('starts comfortable — everything expanded, as the user asked', () => {
    expect(getCanvasDensity()).toBe('comfortable');
  });

  it('toggles and persists under its own localStorage key', () => {
    const { result } = renderHook(() => useCanvasPreferencesActions());
    act(() => result.current.toggleDensity());
    expect(getCanvasDensity()).toBe('compact');
    expect(localStorage.getItem('workflow-canvas-preferences')).toContain('"compact"');
    act(() => result.current.toggleDensity());
    expect(getCanvasDensity()).toBe('comfortable');
  });
});

describe('the toggle in the controls strip', () => {
  it('is labelled by what it will DO, and reports its pressed state', async () => {
    const user = userEvent.setup();
    render(
      <ReactFlowProvider>
        <CanvasControls isLocked={false} onToggleLock={() => {}} />
      </ReactFlowProvider>
    );

    const toggle = screen.getByRole('button', { name: /Compact view/i });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');

    await user.click(toggle);

    expect(getCanvasDensity()).toBe('compact');
    expect(screen.getByRole('button', { name: /Comfortable view/i })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });
});
