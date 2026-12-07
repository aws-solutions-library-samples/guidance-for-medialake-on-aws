/**
 * ArtCropDialog — object-URL lifecycle for File sources.
 *
 * Regression: the preview URL for a File was minted with `URL.createObjectURL`
 * inside `useMemo` and never revoked, so every pick (and every unmount) pinned
 * the picked image's Blob for the life of the document.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  Dialog: ({ isOpen, children }: { isOpen: boolean; children: ReactNode }) =>
    isOpen ? <div role="dialog">{children}</div> : null,
  Button: ({ children, onPress }: { children: ReactNode; onPress?: () => void }) => (
    <button type="button" onClick={onPress}>
      {children}
    </button>
  ),
}));

vi.mock('react-aria-components', () => ({
  Heading: ({ children }: { children: ReactNode }) => <h2>{children}</h2>,
}));

vi.mock('../../crop-select', () => ({
  CropSelect: ({ imageUrl }: { imageUrl: string }) => (
    <img data-testid="crop-image" src={imageUrl} alt="" />
  ),
}));

import { ArtCropDialog } from '../ArtCropDialog';

let minted: string[];
let revoked: string[];
const lastMinted = () => minted[minted.length - 1];
const originalCreate = URL.createObjectURL;
const originalRevoke = URL.revokeObjectURL;

beforeEach(() => {
  minted = [];
  revoked = [];
  URL.createObjectURL = vi.fn(() => {
    const url = `blob:test/${minted.length}`;
    minted.push(url);
    return url;
  });
  URL.revokeObjectURL = vi.fn((url: string) => {
    revoked.push(url);
  });
});

afterEach(() => {
  URL.createObjectURL = originalCreate;
  URL.revokeObjectURL = originalRevoke;
});

function dialog(source: string | File | null) {
  return (
    <ArtCropDialog
      isOpen
      onClose={() => {}}
      source={source}
      slot="banner"
      onConfirm={async () => {}}
    />
  );
}

const fileA = new File(['a'], 'a.png', { type: 'image/png' });
const fileB = new File(['b'], 'b.png', { type: 'image/png' });

describe('ArtCropDialog object URL lifecycle', () => {
  it('previews a File through an object URL and revokes it on unmount', () => {
    const { unmount } = render(dialog(fileA));
    const img = screen.getByTestId('crop-image') as HTMLImageElement;
    expect(img.getAttribute('src')).toBe(lastMinted());

    unmount();
    // Every URL minted for the preview has been released.
    expect(new Set(revoked)).toEqual(new Set(minted));
  });

  it('revokes the previous URL when the File source changes', () => {
    const { rerender, unmount } = render(dialog(fileA));
    const firstUrl = lastMinted();

    rerender(dialog(fileB));
    expect(revoked).toContain(firstUrl);
    const img = screen.getByTestId('crop-image') as HTMLImageElement;
    // The new File renders against its own, live URL — never the revoked one.
    expect(img.getAttribute('src')).toBe(lastMinted());
    expect(revoked).not.toContain(lastMinted());

    unmount();
    expect(new Set(revoked)).toEqual(new Set(minted));
  });

  it('uses a string source directly without minting a URL', () => {
    render(dialog('/media/display/abc.jpg'));
    expect(screen.getByTestId('crop-image').getAttribute('src')).toBe('/media/display/abc.jpg');
    expect(minted).toHaveLength(0);
  });
});
