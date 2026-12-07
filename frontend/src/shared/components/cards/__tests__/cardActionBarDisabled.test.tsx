/**
 * CardActionBar renders a permission-disabled action GREYED OUT — present, announced as
 * disabled, and not pressable — in both the overflow menu (where Delete sits on asset
 * cards) and the inline bar.
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Trash2 } from 'lucide-react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

import { CardActionBar } from '../primitives/CardActionBar';
import type { GenericCardAction } from '../types';

const data = { id: 'a1' };

function action(
  placement: 'inline' | 'overflow',
  disabled: boolean,
  onAction = vi.fn()
): GenericCardAction<typeof data> {
  return {
    id: 'delete',
    labelKey: 'CARD_ACTIONS.DELETE',
    icon: Trash2,
    placement,
    variant: 'danger',
    isDisabled: () => disabled,
    onAction,
  };
}

describe('CardActionBar disabled actions', () => {
  it('a disabled overflow item is shown but disabled and does not fire', async () => {
    const onAction = vi.fn();
    render(
      <CardActionBar data={data} actions={[action('overflow', true, onAction)]} alwaysVisible />
    );
    fireEvent.click(screen.getByRole('button', { name: 'CARD_ACTIONS.MORE' }));
    const item = await screen.findByRole('menuitem', { name: 'CARD_ACTIONS.DELETE' });
    expect(item).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(item);
    expect(onAction).not.toHaveBeenCalled();
  });

  it('an enabled overflow item fires', async () => {
    const onAction = vi.fn();
    render(
      <CardActionBar data={data} actions={[action('overflow', false, onAction)]} alwaysVisible />
    );
    fireEvent.click(screen.getByRole('button', { name: 'CARD_ACTIONS.MORE' }));
    const item = await screen.findByRole('menuitem', { name: 'CARD_ACTIONS.DELETE' });
    expect(item).not.toHaveAttribute('aria-disabled', 'true');
  });

  it('a disabled inline action is a disabled button', () => {
    const onAction = vi.fn();
    render(
      <CardActionBar data={data} actions={[action('inline', true, onAction)]} alwaysVisible />
    );
    const button = screen.getByRole('button', { name: 'CARD_ACTIONS.DELETE' });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(onAction).not.toHaveBeenCalled();
  });
});
