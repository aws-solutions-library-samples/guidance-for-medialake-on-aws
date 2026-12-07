/**
 * Card primitive interaction tests — press-nesting guarantees.
 *
 * Locks in:
 * 1. Pressing CardRoot fires onPress with modifier keys readable
 * 2. Clicking an ActionBar button (favorite) does NOT fire card onPress
 * 3. Toggling the SelectionCheckbox does NOT fire card onPress
 * 4. CardStatusChip renders only for chip-mapped statuses
 * 5. CardProgressBar renders only when progress is defined
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HeartIcon } from 'lucide-react';
import { CardRoot } from '../primitives/CardRoot';
import { CardActionBar } from '../primitives/CardActionBar';
import { CardSelectionCheckbox } from '../primitives/CardSelectionCheckbox';
import { CardStatusChip } from '../primitives/CardStatusChip';
import { CardProgressBar } from '../primitives/CardProgressBar';
import type { AssetCardData, CardAction } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, string>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

afterEach(() => cleanup());

const data: AssetCardData = {
  id: 'a-1',
  filename: 'clip.mp4',
  fileType: 'Video',
  dateCreated: 'Jan 1, 2025',
  dateModified: 'Jan 2, 2025',
  type: 'video',
  tags: [],
};

function makeAction(overrides: Partial<CardAction> = {}): CardAction {
  return {
    id: 'favorite',
    labelKey: 'CARD_ACTIONS.FAVORITE',
    icon: HeartIcon,
    placement: 'inline',
    onAction: vi.fn(),
    ...overrides,
  };
}

describe('CardRoot press semantics', () => {
  it('fires onPress on click with the PressEvent exposing modifiers', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    render(
      <CardRoot aria-label="clip.mp4" onPress={onPress} data-testid="card">
        <span>content</span>
      </CardRoot>
    );

    await user.click(screen.getByTestId('card'));
    expect(onPress).toHaveBeenCalledTimes(1);
    const event = onPress.mock.calls[0][0];
    expect(event).toHaveProperty('shiftKey');
    expect(event).toHaveProperty('metaKey');
    expect(event).toHaveProperty('ctrlKey');
  });

  it('exposes shiftKey=true when shift-clicked (range-selection input)', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    render(
      <CardRoot aria-label="clip.mp4" onPress={onPress} data-testid="card">
        <span>content</span>
      </CardRoot>
    );

    await user.keyboard('{Shift>}');
    await user.click(screen.getByTestId('card'));
    await user.keyboard('{/Shift}');
    expect(onPress.mock.calls[0][0].shiftKey).toBe(true);
  });
});

describe('press nesting (spec risk #3)', () => {
  it('clicking the favorite action does NOT fire card onPress', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    const action = makeAction();

    render(
      <CardRoot aria-label="clip.mp4" onPress={onPress} data-testid="card">
        <CardActionBar data={data} actions={[action]} alwaysVisible />
      </CardRoot>
    );

    await user.click(screen.getByRole('button', { name: 'CARD_ACTIONS.FAVORITE' }));
    expect(action.onAction).toHaveBeenCalledWith(data);
    expect(onPress).not.toHaveBeenCalled();
  });

  it('toggling the selection checkbox does NOT fire card onPress', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    const onChange = vi.fn();

    render(
      <CardRoot aria-label="clip.mp4" onPress={onPress} data-testid="card">
        <CardSelectionCheckbox name="clip.mp4" isSelected={false} onChange={onChange} />
      </CardRoot>
    );

    await user.click(screen.getByRole('checkbox'));
    expect(onChange).toHaveBeenCalledWith(true);
    expect(onPress).not.toHaveBeenCalled();
  });

  it('does not toggle a disabled selection checkbox or fire card onPress', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    const onChange = vi.fn();

    render(
      <CardRoot aria-label="clip.mp4" onPress={onPress} isSelected data-testid="card">
        <CardSelectionCheckbox name="clip.mp4" isSelected isDisabled onChange={onChange} />
      </CardRoot>
    );

    expect(screen.getByTestId('card')).toHaveAttribute('data-selected', 'true');
    await user.click(screen.getByRole('checkbox'));
    expect(onChange).not.toHaveBeenCalled();
    expect(onPress).not.toHaveBeenCalled();
  });
});

describe('CardStatusChip render gating', () => {
  it('renders the chip for exception statuses only', () => {
    const { rerender } = render(<CardStatusChip status="quarantined" />);
    expect(screen.getByText('STATUS.RESTRICTED')).toBeInTheDocument();

    rerender(<CardStatusChip status="active" />);
    expect(screen.queryByText(/STATUS\./)).not.toBeInTheDocument();

    rerender(<CardStatusChip status={undefined} />);
    expect(screen.queryByText(/STATUS\./)).not.toBeInTheDocument();
  });
});

describe('CardProgressBar render gating', () => {
  it('renders only when progress is defined, clamped to 0..100', () => {
    const { rerender } = render(<CardProgressBar progress={42} />);
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '42');

    rerender(<CardProgressBar progress={150} />);
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100');

    rerender(<CardProgressBar />);
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  });
});

// CardRoot focusability — a card is a tab stop only when it can be pressed

describe('CardRoot focusability', () => {
  it('is a tab stop when it has an onPress', () => {
    render(
      <CardRoot aria-label="clip.mp4" onPress={vi.fn()} data-testid="card">
        <div />
      </CardRoot>
    );
    expect(screen.getByTestId('card')).toHaveAttribute('tabindex', '0');
  });

  it('is NOT a tab stop without an onPress', () => {
    // The defect this fixes. `usePress` already treated a card with no `onPress` as
    // non-interactive, but `tabIndex` did not follow — so the card was a stop that
    // took a focus ring and did nothing on Enter.
    render(
      <CardRoot aria-label="clip.mp4" data-testid="card">
        <div />
      </CardRoot>
    );
    expect(screen.getByTestId('card')).toHaveAttribute('tabindex', '-1');
  });

  it('does not double the tab stops of a card nested in a link', async () => {
    // How `CompactEntityCard` is used in the hierarchy and relationship sections: the
    // anchor navigates, the card does not. Two stops per card meant a six-card grid
    // was twelve, half of them dead. DRIVEN rather than read off the DOM — the claim
    // is about where focus actually lands.
    render(
      <>
        <button type="button">before</button>
        <a href="#target" data-testid="link">
          <CardRoot aria-label="Ana Duarte" data-testid="card">
            <div />
          </CardRoot>
        </a>
        <button type="button">after</button>
      </>
    );

    screen.getByRole('button', { name: 'before' }).focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(screen.getByTestId('link'));
    await userEvent.tab();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'after' }));
  });

  it('honours an explicit isFocusable on a non-pressable card', () => {
    // The escape hatch: a card that scrolls needs a way in from the keyboard even
    // with nothing to press (WCAG 2.1.1).
    render(
      <CardRoot aria-label="clip.mp4" isFocusable data-testid="card">
        <div />
      </CardRoot>
    );
    expect(screen.getByTestId('card')).toHaveAttribute('tabindex', '0');
  });

  it('honours an explicit isFocusable={false} on a pressable card', () => {
    render(
      <CardRoot aria-label="clip.mp4" onPress={vi.fn()} isFocusable={false} data-testid="card">
        <div />
      </CardRoot>
    );
    expect(screen.getByTestId('card')).toHaveAttribute('tabindex', '-1');
  });

  it('a disabled card is never a tab stop, whatever isFocusable says', () => {
    render(
      <CardRoot aria-label="clip.mp4" onPress={vi.fn()} isFocusable isDisabled data-testid="card">
        <div />
      </CardRoot>
    );
    expect(screen.getByTestId('card')).toHaveAttribute('tabindex', '-1');
  });

  it('still fires onPress on a card taken out of the tab order', async () => {
    // Removing the tab stop must not remove the pointer affordance.
    const onPress = vi.fn();
    render(
      <CardRoot aria-label="clip.mp4" onPress={onPress} isFocusable={false} data-testid="card">
        <div />
      </CardRoot>
    );
    await userEvent.click(screen.getByTestId('card'));
    expect(onPress).toHaveBeenCalledTimes(1);
  });
});
