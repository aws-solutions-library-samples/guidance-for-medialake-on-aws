/**
 * MoveAccessDialog: the confirmation before a move.
 *
 * It must show who gains and who loses access (counts plus the first names), refuse to offer
 * Move until the preview is in, and call `onConfirm` only from its Move button.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { AccessChange, MovePreview } from '../../types';

const previewMock = vi.hoisted(() => vi.fn());

vi.mock('../../api', () => ({ useMovePreview: previewMock }));

import { MOVE_PREVIEW_NAME_LIMIT, MoveAccessDialog } from '../MoveAccessDialog';

const person = (n: number): AccessChange => ({
  kind: 'user',
  id: `u-${n}`,
  name: `Person ${n}`,
  before: null,
  after: 'viewer',
});

const preview = (gained: AccessChange[], lost: AccessChange[], extra = 0): MovePreview => ({
  gained: { count: gained.length + extra, items: gained },
  lost: { count: lost.length, items: lost },
  tenantWide: null,
});

function renderDialog(over: Partial<React.ComponentProps<typeof MoveAccessDialog>> = {}) {
  const onConfirm = vi.fn();
  const onCancel = vi.fn();
  render(
    <MoveAccessDialog
      isOpen
      collectionId="c-1"
      collectionName="Finals"
      parentId="p-2"
      destinationName="Campaign"
      onCancel={onCancel}
      onConfirm={onConfirm}
      {...over}
    />
  );
  return { onConfirm, onCancel };
}

beforeEach(() => previewMock.mockReset());

describe('MoveAccessDialog', () => {
  it('asks for the preview of the destination parent', () => {
    previewMock.mockReturnValue({ isLoading: true, isError: false, data: undefined });
    renderDialog();
    expect(previewMock).toHaveBeenCalledWith('c-1', 'p-2', { enabled: true });
  });

  it('does not offer Move while the preview is loading', () => {
    previewMock.mockReturnValue({ isLoading: true, isError: false, data: undefined });
    renderDialog();
    expect(screen.getByTestId('move-preview-loading')).toBeInTheDocument();
    expect(screen.getByTestId('move-access-confirm')).toBeDisabled();
  });

  it('does not offer Move when the preview failed, and says nothing moved', () => {
    previewMock.mockReturnValue({ isLoading: false, isError: true, data: undefined });
    renderDialog();
    expect(screen.getByTestId('move-preview-error')).toBeInTheDocument();
    expect(screen.getByTestId('move-access-confirm')).toBeDisabled();
  });

  it('lists the counts and names of who gains and who loses access', () => {
    previewMock.mockReturnValue({
      isLoading: false,
      isError: false,
      data: preview([person(1), person(2)], [person(3)]),
    });
    renderDialog();
    const gained = screen.getByTestId('move-preview-gained');
    expect(gained).toHaveTextContent('(2)');
    expect(gained).toHaveTextContent('Person 1');
    expect(gained).toHaveTextContent('Person 2');
    const lost = screen.getByTestId('move-preview-lost');
    expect(lost).toHaveTextContent('(1)');
    expect(lost).toHaveTextContent('Person 3');
  });

  it('shows only the first 20 names and counts the rest', () => {
    const many = Array.from({ length: MOVE_PREVIEW_NAME_LIMIT + 5 }, (_, i) => person(i));
    previewMock.mockReturnValue({
      isLoading: false,
      isError: false,
      data: preview(many, []),
    });
    renderDialog();
    const gained = screen.getByTestId('move-preview-gained');
    expect(gained.querySelectorAll('li')).toHaveLength(MOVE_PREVIEW_NAME_LIMIT + 1);
    expect(gained).toHaveTextContent('Person 19');
    expect(gained).not.toHaveTextContent('Person 20');
    expect(gained).toHaveTextContent('5');
  });

  it('says plainly when nobody is affected', () => {
    previewMock.mockReturnValue({ isLoading: false, isError: false, data: preview([], []) });
    renderDialog();
    expect(screen.getByTestId('move-preview-gained')).toHaveTextContent('(0)');
    expect(screen.getByTestId('move-preview-lost')).toHaveTextContent('(0)');
  });

  it('calls onConfirm only from Move, and onCancel from Cancel', async () => {
    previewMock.mockReturnValue({ isLoading: false, isError: false, data: preview([], []) });
    const { onConfirm, onCancel } = renderDialog();
    expect(onConfirm).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('move-access-confirm'));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('button', { name: /cancel/i }));
    expect(onCancel).toHaveBeenCalled();
  });

  it('reports a tenant-wide change', () => {
    previewMock.mockReturnValue({
      isLoading: false,
      isError: false,
      data: { ...preview([], []), tenantWide: { before: false, after: true } },
    });
    renderDialog();
    expect(screen.getByTestId('move-preview-tenant')).toBeInTheDocument();
  });
});
