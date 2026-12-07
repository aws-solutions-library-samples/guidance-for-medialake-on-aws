/**
 * A card without onPress must not swallow its wrapper's click.
 *
 * Entity pages wrap relationship and hierarchy cards in a <Link>. react-aria's usePress,
 * when disabled, calls preventDefault on click, which cancelled the link's navigation:
 * clicking a participant card on an interview page did nothing (found on a test deployment).
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { CardRoot } from '../CardRoot';

describe('CardRoot inside a link', () => {
  it('leaves the click to the wrapping link when it has no onPress', () => {
    render(
      <a href="/metadata/entities/e-1" data-testid="link">
        <CardRoot aria-label="Vonnie Quinn, Person" data-testid="card">
          <h3 data-testid="title">Vonnie Quinn</h3>
        </CardRoot>
      </a>
    );
    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    screen.getByTestId('title').dispatchEvent(click);
    expect(click.defaultPrevented).toBe(false);
  });

  it('still calls onPress when the card is the press target', () => {
    const onPress = vi.fn();
    render(
      <CardRoot aria-label="Card" onPress={onPress} data-testid="card">
        <span>body</span>
      </CardRoot>
    );
    fireEvent.click(screen.getByTestId('card'));
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it('still cancels a click on a disabled card that has an onPress', () => {
    const onPress = vi.fn();
    render(
      <CardRoot aria-label="Card" onPress={onPress} isDisabled data-testid="card">
        <span data-testid="body">body</span>
      </CardRoot>
    );
    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    screen.getByTestId('body').dispatchEvent(click);
    expect(onPress).not.toHaveBeenCalled();
    expect(click.defaultPrevented).toBe(true);
  });
});
