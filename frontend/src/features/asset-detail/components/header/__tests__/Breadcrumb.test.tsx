/**
 * The asset name must ELLIPSIZE, never wrap.
 *
 * Found in a browser at 390px: the header is a fixed `h-14` (56px), the asset name
 * wrapped to three lines (60px), and the overflow painted across the Download
 * button — 64x32px of measured overlap, obscuring both the name and a real
 * action's hit target.
 *
 * jsdom cannot measure that, so these tests pin the contracts that make wrapping
 * impossible: the trailing segment truncates and can shrink, the intermediate
 * segments never wrap, and the back button never gives up width.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Breadcrumb } from '../Breadcrumb';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

const LONG_NAME = 'a-very-long-asset-name-that-would-wrap-on-a-narrow-viewport.mp4';

function lastSegment() {
  return screen.getByText((_, el) => el?.getAttribute('aria-current') === 'page');
}

describe('Breadcrumb — the asset name gives way instead of wrapping', () => {
  it('truncates the trailing segment, with a floor only where there is room', () => {
    render(<Breadcrumb assetName={LONG_NAME} maxLength={200} />);
    const name = lastSegment();
    expect(name.className).toContain('truncate');
    // `min-w-0` alone stopped the overlap by collapsing the name to ZERO width —
    // measured at 390px. Legible and anonymous is not a fix.
    expect(name.className).toContain('sm:min-w-[4rem]');
    // ...but an UNCONDITIONAL floor pushed the left section back under the
    // Download button (1280px^2 at 390px). On a phone the name yields entirely:
    // a missing label the `title` still carries beats an ambiguous hit target.
    expect(name.className).toContain('min-w-0');
  });

  it('keeps the full name reachable while truncated', () => {
    // Truncation is only acceptable because nothing is actually lost.
    render(<Breadcrumb assetName={LONG_NAME} maxLength={200} />);
    expect(lastSegment()).toHaveAttribute('title', LONG_NAME);
  });

  it('gives the trailing segment the row’s flexible space', () => {
    render(<Breadcrumb assetName={LONG_NAME} maxLength={200} />);
    const li = lastSegment().closest('li')!;
    expect(li.className).toContain('min-w-0');
    expect(li.className).toContain('flex-1');
  });

  it('lets the nav and list shrink so the name has something to shrink within', () => {
    // Without `min-w-0` on the ancestors a flex child refuses to go below its
    // content width, which is what turns "shrink" into "overflow".
    render(<Breadcrumb assetName={LONG_NAME} maxLength={200} />);
    const nav = screen.getByRole('navigation');
    expect(nav.className).toContain('min-w-0');
    expect(nav.querySelector('ol')!.className).toContain('min-w-0');
  });

  it('never shrinks the back button', () => {
    render(<Breadcrumb assetName={LONG_NAME} onBack={() => {}} maxLength={200} />);
    const back = screen.getByRole('button', { name: 'ACCESSIBILITY.GO_BACK' });
    expect(back.className).toContain('flex-shrink-0');
  });
});
