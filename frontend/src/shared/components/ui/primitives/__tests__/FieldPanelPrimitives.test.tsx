/**
 * FieldBox, StatusChip, ClampedText and StickyFooter.
 */

import { describe, it, expect, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { FieldBox, FieldBoxStack } from '../FieldBox';
import { StatusChip, type StatusChipKind } from '../StatusChip';
import { ClampedText } from '../ClampedText';
import { StickyFooter } from '../StickyFooter';

describe('FieldBox', () => {
  it('renders its slots and is never a tab stop', () => {
    render(
      <FieldBox
        data-testid="box"
        label={<span>Modality</span>}
        help="What to embed."
        facts={['Runs as a job and emits Async job', null, false]}
      >
        <input aria-label="Modality" />
      </FieldBox>
    );
    const box = screen.getByTestId('box');
    expect(box.hasAttribute('tabindex')).toBe(false);
    expect(box.querySelector('[data-slot="label-row"]')?.textContent).toBe('Modality');
    expect(box.querySelector('[data-slot="help"]')?.textContent).toBe('What to embed.');
    // Null and false facts are dropped rather than rendered as empty lines.
    expect(box.querySelectorAll('[data-slot="facts"] li')).toHaveLength(1);
  });

  it.each([
    ['missing', 'ring-[var(--tier-warning-raw)]'],
    ['error', 'ring-[var(--tier-danger-raw)]'],
  ] as const)('draws the %s ring', (status, ring) => {
    render(<FieldBox data-testid="box" status={status} />);
    const box = screen.getByTestId('box');
    expect(box.getAttribute('data-status')).toBe(status);
    expect(box.className).toContain('ring-2');
    expect(box.className).toContain(ring);
  });

  it('stacks boxes 6 px apart', () => {
    render(<FieldBoxStack data-testid="stack" />);
    expect(screen.getByTestId('stack').className).toContain('gap-1.5');
  });
});

describe('StatusChip', () => {
  const kinds: StatusChipKind[] = [
    'must-set',
    'pre-filled',
    'changed',
    'fixed-lock',
    'fixed-link',
    'error',
  ];

  it.each(kinds)('%s is a 20 px non-wrapping pill with an icon and its words', (kind) => {
    render(<StatusChip kind={kind}>Words</StatusChip>);
    const chip = screen.getByText('Words');
    expect(chip.getAttribute('data-kind')).toBe(kind);
    expect(chip.className).toContain('h-5');
    expect(chip.className).toContain('whitespace-nowrap');
    expect(chip.querySelector('[aria-hidden="true"]')).not.toBeNull();
  });

  it('keeps Must set at weight 600 whether empty or set, and turns neutral once set', () => {
    const { rerender } = render(<StatusChip kind="must-set">Must set</StatusChip>);
    const empty = screen.getByText('Must set');
    expect(empty.className).toContain('font-semibold');
    expect(empty.className).toContain('text-[var(--tier-warning-ink)]');
    expect(empty.getAttribute('data-satisfied')).toBe('false');

    rerender(
      <StatusChip kind="must-set" satisfied>
        Must set
      </StatusChip>
    );
    const set = screen.getByText('Must set');
    expect(set.className).toContain('font-semibold');
    expect(set.className).not.toContain('text-[var(--tier-warning-ink)]');
    expect(set.getAttribute('data-satisfied')).toBe('true');
  });

  it('paints Changed in the fixed Changed teal, never the accent', () => {
    render(<StatusChip kind="changed">Changed</StatusChip>);
    const chip = screen.getByText('Changed');
    expect(chip.className).toContain('text-[var(--changed-ink)]');
    expect(chip.className).not.toContain('--color-accent');
  });
});

describe('ClampedText', () => {
  const realScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
  const realClient = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');

  function fakeLayout(scrollHeight: number, clientHeight: number) {
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get: () => scrollHeight,
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get: () => clientHeight,
    });
  }

  afterEach(() => {
    if (realScroll) Object.defineProperty(HTMLElement.prototype, 'scrollHeight', realScroll);
    if (realClient) Object.defineProperty(HTMLElement.prototype, 'clientHeight', realClient);
  });

  it('shows no More when the text fits', () => {
    fakeLayout(36, 36);
    render(<ClampedText>Turns an asset into vectors for semantic search.</ClampedText>);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('shows More when the text is cut, and it opens and closes the text', async () => {
    const user = userEvent.setup();
    fakeLayout(72, 36);
    render(<ClampedText lines={2}>A long summary that wraps past two lines.</ClampedText>);
    const toggle = screen.getByRole('button', { name: 'More' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    const controlled = document.getElementById(toggle.getAttribute('aria-controls')!);
    expect(controlled?.textContent).toBe('A long summary that wraps past two lines.');
    expect((controlled as HTMLElement).style.webkitLineClamp).toBe('2');

    await user.click(toggle);
    const less = screen.getByRole('button', { name: 'Less' });
    expect(less.getAttribute('aria-expanded')).toBe('true');
    expect((controlled as HTMLElement).style.webkitLineClamp).toBe('');

    await user.click(less);
    expect(screen.getByRole('button', { name: 'More' }).getAttribute('aria-expanded')).toBe(
      'false'
    );
  });

  it('keeps the full text in the DOM while clamped', () => {
    fakeLayout(72, 36);
    render(<ClampedText>Every word is still here.</ClampedText>);
    expect(screen.getByText('Every word is still here.')).toBeDefined();
  });
});

describe('StickyFooter', () => {
  it('renders the summary above the actions, and start actions on the left', () => {
    render(
      <StickyFooter
        summary={<div role="alert">2 problems to fix</div>}
        start={<button>Revert</button>}
      >
        <button>Cancel</button>
        <button>Save</button>
      </StickyFooter>
    );
    expect(screen.getByRole('alert').textContent).toBe('2 problems to fix');
    const buttons = screen.getAllByRole('button').map((b) => b.textContent);
    expect(buttons).toEqual(['Revert', 'Cancel', 'Save']);
  });

  it('omits the summary row when there is no summary', () => {
    const { container } = render(
      <StickyFooter>
        <button>Save</button>
      </StickyFooter>
    );
    expect(container.querySelector('[data-slot="summary"]')).toBeNull();
  });
});
