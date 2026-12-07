/**
 * ArtCredit — the credit a licensed image obliges us to show.
 *
 * These assert an obligation, not a preference. A CC BY image may be used only if
 * the creator, licence and source are credited where a viewer can reach them, and
 * if modifications are indicated — and we always crop, so the modification note is
 * never decorative.
 *
 * The complement to these tests lives server-side: the API refuses to STORE art
 * whose licence requires credit unless the creator, licence code, licence URL and
 * source page are all present. So this component never has to render half a credit,
 * and the case it must get right is the reverse one — rendering NOTHING for art
 * that needs no credit, so an unattributed upload does not grow a meaningless
 * affordance.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import { ArtCredit, hasDisplayableCredit } from '../ArtCredit';

const FULL = {
  creatorName: 'A. Photographer',
  creatorUrl: 'https://commons.wikimedia.org/wiki/User:APhotographer',
  licenseCode: 'CC-BY-4.0',
  licenseUrl: 'https://creativecommons.org/licenses/by/4.0/',
  sourcePageUrl: 'https://commons.wikimedia.org/wiki/File:X.jpg',
  attributionRequired: true,
  modifications: ['cropped'],
};

describe('hasDisplayableCredit', () => {
  it('is false for absent or empty attribution', () => {
    expect(hasDisplayableCredit(undefined)).toBe(false);
    expect(hasDisplayableCredit(null)).toBe(false);
    expect(hasDisplayableCredit({})).toBe(false);
  });

  it('is true with a creator name', () => {
    expect(hasDisplayableCredit({ creatorName: 'A. Photographer' })).toBe(true);
  });

  it('is true with only a pre-composed credit line', () => {
    // Some sources supply a composed string and nothing else; rendering that
    // verbatim is exactly what they ask for.
    expect(hasDisplayableCredit({ creditLine: 'Photo: Example News / CC BY' })).toBe(true);
  });

  it('is false for a licence with no attributable party', () => {
    // A CC0 image has a licence code and needs no credit — an affordance here
    // would be a control that says nothing.
    expect(hasDisplayableCredit({ licenseCode: 'CC0-1.0' })).toBe(false);
  });
});

describe('ArtCredit', () => {
  it('renders nothing when there is no credit to show', () => {
    const { container } = render(<ArtCredit attribution={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for a licence that needs no attributable party', () => {
    const { container } = render(<ArtCredit attribution={{ licenseCode: 'CC0-1.0' }} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('exposes the credit through a keyboard-reachable affordance', async () => {
    const user = userEvent.setup();
    render(<ArtCredit attribution={FULL} />);

    // A button, not a hover-only tooltip: the credit has to be reachable without a
    // pointer for the obligation to hold.
    const trigger = screen.getByTestId('art-credit-trigger');
    expect(trigger.tagName).toBe('BUTTON');

    await user.click(trigger);
    expect(await screen.findByTestId('art-credit-popover')).toBeInTheDocument();
  });

  it('shows creator, licence and source, each linked where a URL exists', async () => {
    const user = userEvent.setup();
    render(<ArtCredit attribution={FULL} />);
    await user.click(screen.getByTestId('art-credit-trigger'));

    expect(await screen.findByTestId('art-credit-creator')).toHaveTextContent('A. Photographer');
    expect(screen.getByTestId('art-credit-license')).toHaveTextContent('CC-BY-4.0');
    const source = screen.getByTestId('art-credit-source');
    expect(source).toHaveAttribute('href', FULL.sourcePageUrl);
    // Third-party links: no referrer leak, no window.opener, no ranking transfer.
    expect(source).toHaveAttribute('rel', expect.stringContaining('noopener'));
    expect(source).toHaveAttribute('target', '_blank');
  });

  it('indicates that the image was modified', async () => {
    const user = userEvent.setup();
    render(<ArtCredit attribution={FULL} />);
    await user.click(screen.getByTestId('art-credit-trigger'));

    // CC BY 4.0 requires indicating that changes were made, and framing an image
    // for a slot always changes it.
    expect(await screen.findByTestId('art-credit-modified')).toBeInTheDocument();
  });

  it('does not claim a modification that was not recorded', async () => {
    const user = userEvent.setup();
    render(<ArtCredit attribution={{ ...FULL, modifications: [] }} />);
    await user.click(screen.getByTestId('art-credit-trigger'));

    await screen.findByTestId('art-credit-popover');
    expect(screen.queryByTestId('art-credit-modified')).not.toBeInTheDocument();
  });

  it('prefers a pre-composed credit line over recomposing one', async () => {
    const user = userEvent.setup();
    render(<ArtCredit attribution={{ ...FULL, creditLine: 'Photo: Example News / CC BY 4.0' }} />);
    await user.click(screen.getByTestId('art-credit-trigger'));

    // Recomposing from parts would misstate what the source asked for.
    expect(await screen.findByTestId('art-credit-line')).toHaveTextContent('Example News');
    expect(screen.queryByTestId('art-credit-creator')).not.toBeInTheDocument();
  });
});
