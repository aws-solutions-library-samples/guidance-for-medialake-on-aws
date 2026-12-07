import { useEffect, useState } from 'react';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@tanstack/react-router', () => ({
  useBlocker: vi.fn(),
}));
vi.mock('@/shared/components/feedback', () => ({
  confirm: vi.fn(async () => true),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import {
  SegmentEditorGuardProvider,
  useSegmentEditorGuard,
} from '../../../context/SegmentEditorGuardContext';
import { AssetDetailLayout, type AssetDetailLayoutProps } from '../AssetDetailLayout';

function DirtyPanelProbe({
  side,
  onMount,
  onUnmount,
}: {
  side: 'left' | 'right';
  onMount: () => void;
  onUnmount: () => void;
}) {
  const [draft, setDraft] = useState('');
  const { setDirty } = useSegmentEditorGuard();
  const dirty = draft.length > 0;

  useEffect(() => {
    onMount();
    return onUnmount;
  }, [onMount, onUnmount]);
  useEffect(() => {
    if (side === 'right') setDirty(dirty);
  }, [dirty, setDirty, side]);
  useEffect(
    () => () => {
      if (side === 'right') setDirty(false);
    },
    [setDirty, side]
  );

  return (
    <label>
      {side} draft
      <input
        aria-label={`${side} draft`}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />
    </label>
  );
}

function GuardState() {
  const { isDirty } = useSegmentEditorGuard();
  return <output data-testid="guard-state">{isDirty ? 'dirty' : 'clean'}</output>;
}

function Harness({
  leftMount,
  leftUnmount,
  rightMount,
  rightUnmount,
  ...layout
}: Omit<AssetDetailLayoutProps, 'leftPanel' | 'rightPanel' | 'header' | 'centerContent'> & {
  leftMount: () => void;
  leftUnmount: () => void;
  rightMount: () => void;
  rightUnmount: () => void;
}) {
  return (
    <SegmentEditorGuardProvider>
      <GuardState />
      <AssetDetailLayout
        {...layout}
        onToggleActivePanel={() => undefined}
        onSetActivePanel={() => undefined}
        leftPanel={<DirtyPanelProbe side="left" onMount={leftMount} onUnmount={leftUnmount} />}
        rightPanel={<DirtyPanelProbe side="right" onMount={rightMount} onUnmount={rightUnmount} />}
        header={<button type="button">header action</button>}
        centerContent={<button type="button">player action</button>}
      />
    </SegmentEditorGuardProvider>
  );
}

const stableCallback = () => undefined;

afterEach(cleanup);

describe('AssetDetailLayout responsive panel identity', () => {
  it('preserves the right editor session and focus across wide, compact, and stacked modes', async () => {
    const rightMount = vi.fn();
    const rightUnmount = vi.fn();
    const view = render(
      <Harness
        showBothPanels
        activePanel="right"
        leftMount={stableCallback}
        leftUnmount={stableCallback}
        rightMount={rightMount}
        rightUnmount={rightUnmount}
      />
    );
    const draft = screen.getByRole('textbox', { name: 'right draft' });
    await userEvent.type(draft, 'unsaved');
    expect(screen.getByTestId('guard-state')).toHaveTextContent('dirty');
    expect(draft).toHaveFocus();

    view.rerender(
      <Harness
        showBothPanels={false}
        inlineSinglePanel
        activePanel="right"
        leftMount={stableCallback}
        leftUnmount={stableCallback}
        rightMount={rightMount}
        rightUnmount={rightUnmount}
      />
    );
    expect(screen.getByRole('textbox', { name: 'right draft' })).toBe(draft);
    expect(draft).toHaveValue('unsaved');
    expect(draft).toHaveFocus();

    view.rerender(
      <Harness
        showBothPanels={false}
        inlineSinglePanel={false}
        tabletStacked
        activePanel="right"
        leftMount={stableCallback}
        leftUnmount={stableCallback}
        rightMount={rightMount}
        rightUnmount={rightUnmount}
      />
    );
    expect(screen.getByRole('textbox', { name: 'right draft' })).toBe(draft);
    expect(draft).toHaveValue('unsaved');
    expect(draft).toHaveFocus();
    expect(screen.getByRole('region', { name: 'ACCESSIBILITY.ASSET_DETAIL_VIEW' })).toHaveClass(
      'grid-cols-1'
    );
    expect(screen.getByTestId('guard-state')).toHaveTextContent('dirty');
    expect(rightMount).toHaveBeenCalledOnce();
    expect(rightUnmount).not.toHaveBeenCalled();

    view.rerender(
      <Harness
        showBothPanels={false}
        inlineSinglePanel={false}
        tabletStacked
        activePanel="left"
        leftMount={stableCallback}
        leftUnmount={stableCallback}
        rightMount={rightMount}
        rightUnmount={rightUnmount}
      />
    );
    expect(screen.queryByRole('textbox', { name: 'right draft' })).toBeNull();
    expect(rightUnmount).toHaveBeenCalledOnce();
    await waitFor(() => expect(screen.getByTestId('guard-state')).toHaveTextContent('clean'));
  });

  it('preserves the left panel identity while its DOM order follows the visual mode', () => {
    const leftMount = vi.fn();
    const leftUnmount = vi.fn();
    const view = render(
      <Harness
        showBothPanels
        activePanel="left"
        leftMount={leftMount}
        leftUnmount={leftUnmount}
        rightMount={stableCallback}
        rightUnmount={stableCallback}
      />
    );
    const draft = screen.getByRole('textbox', { name: 'left draft' });

    view.rerender(
      <Harness
        showBothPanels={false}
        inlineSinglePanel
        activePanel="left"
        leftMount={leftMount}
        leftUnmount={leftUnmount}
        rightMount={stableCallback}
        rightUnmount={stableCallback}
      />
    );
    expect(screen.getByRole('textbox', { name: 'left draft' })).toBe(draft);
    expect(
      document.querySelector('#left-panel')?.nextElementSibling?.nextElementSibling
    ).toHaveTextContent('header action');

    view.rerender(
      <Harness
        showBothPanels={false}
        inlineSinglePanel={false}
        activePanel="left"
        leftMount={leftMount}
        leftUnmount={leftUnmount}
        rightMount={stableCallback}
        rightUnmount={stableCallback}
      />
    );
    expect(screen.getByRole('textbox', { name: 'left draft' })).toBe(draft);
    expect(document.querySelector('#left-panel')?.previousElementSibling).toBeTruthy();
    expect(leftMount).toHaveBeenCalledOnce();
    expect(leftUnmount).not.toHaveBeenCalled();
  });
});
