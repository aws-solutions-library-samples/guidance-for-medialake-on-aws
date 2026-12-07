/**
 * CardThumbnail tests — dead `/media/thumb/*` paths degrade to a placeholder.
 *
 * Locks in the fix for the "random broken thumbnail" 403: a thumbnail whose
 * object the media plane will not serve must fall back to the type icon rather
 * than render the browser's broken-image glyph — while still cooperating with the
 * media-session's one cold-load retry (first error tolerated, fallback only after
 * the retry is spent).
 */

import { describe, it, expect, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import { CardThumbnail } from '../CardThumbnail';

afterEach(() => cleanup());

const FALLBACK = <div data-testid="placeholder">icon</div>;

function renderThumb(src = '/media/thumb/tenant/default/a/thumb.webp') {
  return render(<CardThumbnail src={src} alt="clip" objectFit="cover" fallback={FALLBACK} />);
}

describe('CardThumbnail', () => {
  it('renders the image by default', () => {
    renderThumb();
    const img = screen.getByRole('img', { name: 'clip' });
    expect(img).toHaveAttribute('src', '/media/thumb/tenant/default/a/thumb.webp');
    expect(screen.queryByTestId('placeholder')).toBeNull();
  });

  it('keeps the image on the first error, so the media-session retry can heal it', () => {
    renderThumb();
    const img = screen.getByRole('img', { name: 'clip' });
    fireEvent.error(img);
    // Still the image — the media session gets its one reset-src retry before we
    // give up. Showing the placeholder here would defeat the cold-load heal.
    expect(screen.getByRole('img', { name: 'clip' })).toBeInTheDocument();
    expect(screen.queryByTestId('placeholder')).toBeNull();
  });

  it('falls back to the placeholder after the retry also fails', () => {
    renderThumb();
    const img = screen.getByRole('img', { name: 'clip' });
    fireEvent.error(img); // initial
    fireEvent.error(img); // retry failed → genuinely dead
    expect(screen.getByTestId('placeholder')).toBeInTheDocument();
    expect(screen.queryByRole('img', { name: 'clip' })).toBeNull();
  });

  it('resets its failure verdict when the source changes (virtualized reuse)', () => {
    const { rerender } = renderThumb('/media/thumb/tenant/default/a/thumb.webp');
    const img = screen.getByRole('img', { name: 'clip' });
    fireEvent.error(img);
    fireEvent.error(img);
    expect(screen.getByTestId('placeholder')).toBeInTheDocument();

    // A recycled node now points at a different, healthy asset.
    rerender(
      <CardThumbnail
        src="/media/thumb/tenant/default/b/thumb.webp"
        alt="other"
        objectFit="cover"
        fallback={FALLBACK}
      />
    );
    const next = screen.getByRole('img', { name: 'other' });
    expect(next).toHaveAttribute('src', '/media/thumb/tenant/default/b/thumb.webp');
    expect(screen.queryByTestId('placeholder')).toBeNull();
  });
});
