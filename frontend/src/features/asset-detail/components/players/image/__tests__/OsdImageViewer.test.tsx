/**
 * OsdImageViewer's two empty states, which used to be one.
 *
 * "No viewing proxy resolved" and "a proxy failed to load" are different facts and
 * they were reported identically, as a red "Failed to load image". Every asset is
 * in the first state between the connector registering it and the default pipelines
 * producing a proxy — and the generated-media save links straight to the asset page
 * as soon as registration resolves, so a user following that link lands inside that
 * window and is told something is broken when nothing is.
 *
 * Found by driving the real UI: a saved asset with only `source/original` showed the
 * error, and the network trace showed no image request had even been attempted.
 *
 * Distinct from the `VALIDATION_ERROR` drift in `api/__tests__/playback.test.ts`,
 * which produced the SAME message from a different cause (the resolve contract) and
 * is separately fixed.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// The viewer itself is irrelevant here — these tests are about the branch taken
// BEFORE it renders.
vi.mock('@/shared/imaging/viewer-osd', () => ({
  OsdViewer: ({ source }: { source: { url: string } }) => <div data-testid="osd">{source.url}</div>,
}));

const OsdImageViewer = (await import('../OsdImageViewer')).default;

const asset = (over: Record<string, unknown> = {}) =>
  ({ type: 'image', name: 'generated.png', ...over }) as never;

describe('no viewing proxy yet', () => {
  it('does not call it a failure', () => {
    render(<OsdImageViewer asset={asset({ url: undefined })} />);
    expect(screen.getByText('PLAYER.NO_PREVIEW_YET')).toBeInTheDocument();
    expect(screen.queryByText('PLAYER.FAILED_TO_LOAD_IMAGE')).toBeNull();
  });

  it('does not use error styling', () => {
    // A red panel sends people looking for a fault that does not exist.
    const { container } = render(<OsdImageViewer asset={asset({ url: undefined })} />);
    expect(container.querySelector('.bg-status-error-bg')).toBeNull();
    expect(container.querySelector('.text-status-error-text')).toBeNull();
  });

  it('treats an empty url the same as a missing one', () => {
    render(<OsdImageViewer asset={asset({ url: '' })} />);
    expect(screen.getByText('PLAYER.NO_PREVIEW_YET')).toBeInTheDocument();
  });
});

describe('a resolved proxy', () => {
  it('renders the viewer instead of any empty state', () => {
    render(<OsdImageViewer asset={asset({ url: '/media/proxy/a.webp' })} />);
    expect(screen.getByTestId('osd')).toHaveTextContent('/media/proxy/a.webp');
    expect(screen.queryByText('PLAYER.NO_PREVIEW_YET')).toBeNull();
  });
});
