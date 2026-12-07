/**
 * TenantBrandingEditor — preview lifecycle and the stubbed upload.
 *
 * Regressions covered:
 * - Preview object URLs were never revoked (every re-pick and unmount leaked).
 * - Async file processing could finish out of order, so an earlier, slower pick
 *   overwrote a later one.
 * - Save sent the tab-local `blob:` preview URLs to the theme-policy API as the
 *   stored branding URLs. Upload is now a stub that persists nothing.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import type { TenantBranding } from '@/config/theme-types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@/shared/components/ui/primitives', () => {
  const Surface = ({ children }: { children: ReactNode }) => <div>{children}</div>;
  Surface.Header = Surface;
  Surface.Body = Surface;
  Surface.Footer = Surface;
  return {
    Surface,
    Button: ({ children, onPress }: { children: ReactNode; onPress?: () => void }) => (
      <button type="button" onClick={onPress}>
        {children}
      </button>
    ),
    Input: ({ label, value }: { label: string; value: string }) => (
      <input aria-label={label} value={value} readOnly />
    ),
  };
});

import { TenantBrandingEditor } from '../TenantBrandingEditor';

const BRANDING: TenantBranding = {
  faviconUrl: '/media/display/tenant/t-1/branding/org/favicon/abc.png',
  smallLogoUrl: null,
  fullLogoUrl: null,
  logoAltText: '',
  orgDisplayName: 'Example News',
};

const FAVICON_INPUT = 'TENANT_BRANDING.UPLOAD TENANT_BRANDING.FAVICON_LABEL';

// --- object URL bookkeeping -------------------------------------------------
let minted: string[];
let revoked: string[];
const originalCreate = URL.createObjectURL;
const originalRevoke = URL.revokeObjectURL;

// --- controllable image loading (jsdom never loads images) ------------------
const OriginalImage = globalThis.Image;
let pendingImages: Array<{ src: string; load: () => void }>;

class ControlledImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  naturalWidth = 64;
  naturalHeight = 64;
  set src(value: string) {
    pendingImages.push({ src: value, load: () => this.onload?.() });
  }
}

beforeEach(() => {
  minted = [];
  revoked = [];
  pendingImages = [];
  URL.createObjectURL = vi.fn(() => {
    const url = `blob:test/${minted.length}`;
    minted.push(url);
    return url;
  });
  URL.revokeObjectURL = vi.fn((url: string) => {
    revoked.push(url);
  });
  // @ts-expect-error test double
  globalThis.Image = ControlledImage;
  // Canvas re-encode used for EXIF stripping.
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    drawImage: () => {},
  } as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(function (cb) {
    cb(new Blob(['stripped'], { type: 'image/png' }));
  });
});

afterEach(() => {
  URL.createObjectURL = originalCreate;
  URL.revokeObjectURL = originalRevoke;
  globalThis.Image = OriginalImage;
  vi.restoreAllMocks();
});

const svg = (name: string) => new File(['<svg/>'], name, { type: 'image/svg+xml' });
const png = (name: string) => new File(['png'], name, { type: 'image/png' });

/** The URLs minted for PREVIEWS (excludes the temp URLs the helpers revoke themselves). */
function previewUrls() {
  return screen
    .queryAllByRole('img')
    .map((img) => img.getAttribute('src'))
    .filter((src): src is string => !!src?.startsWith('blob:'));
}

async function pick(file: File) {
  await act(async () => {
    fireEvent.change(screen.getByLabelText(FAVICON_INPUT), { target: { files: [file] } });
  });
}

describe('TenantBrandingEditor', () => {
  it('revokes the previous preview on re-pick and every preview on unmount', async () => {
    const { unmount } = render(<TenantBrandingEditor branding={BRANDING} onSave={vi.fn()} />);

    await pick(svg('a.svg'));
    const [first] = previewUrls();
    expect(first).toMatch(/^blob:/);
    expect(screen.getByTestId('upload-pending')).toBeInTheDocument();

    await pick(svg('b.svg'));
    const [second] = previewUrls();
    expect(second).not.toBe(first);
    expect(revoked).toContain(first);
    expect(revoked).not.toContain(second);

    unmount();
    expect(new Set(revoked)).toEqual(new Set(minted));
  });

  it('never persists a blob: preview URL — the stubbed upload saves no image URL', async () => {
    const onSave = vi.fn();
    render(<TenantBrandingEditor branding={BRANDING} onSave={onSave} />);

    await pick(svg('a.svg'));
    await act(async () => {
      fireEvent.click(screen.getByText('TENANT_BRANDING.SAVE'));
    });

    expect(onSave).toHaveBeenCalledTimes(1);
    const updates = onSave.mock.calls[0][0] as Partial<TenantBranding>;
    expect(updates).not.toHaveProperty('faviconUrl');
    expect(JSON.stringify(updates)).not.toContain('blob:');
    expect(updates.orgDisplayName).toBe('Example News');
  });

  it('ignores an earlier pick that finishes after a later one', async () => {
    render(<TenantBrandingEditor branding={BRANDING} onSave={vi.fn()} />);

    await pick(png('slow.png')); // waits on its dimension probe
    await pick(svg('fast.svg')); // no async probe: resolves immediately
    const [fastUrl] = previewUrls();
    expect(fastUrl).toMatch(/^blob:/);

    // Now let the slow pick finish: its dimension probe, then the EXIF re-encode
    // (which loads the image a second time).
    for (let round = 0; round < 5 && pendingImages.length > 0; round++) {
      const batch = pendingImages.splice(0);
      await act(async () => {
        for (const img of batch) img.load();
      });
    }
    expect(pendingImages).toHaveLength(0);

    // The later pick still owns the preview; the stale one never replaced it.
    expect(previewUrls()).toEqual([fastUrl]);
  });
});
