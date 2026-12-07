/**
 * MediaPreviewModal — Unit Tests.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { MediaPreviewModal } from '../MediaPreviewModal';

describe('MediaPreviewModal', () => {
  it('renders an image when allowed', () => {
    render(
      <MediaPreviewModal
        isOpen
        onClose={() => {}}
        media={{ kind: 'image', url: 'https://x/i.png', label: 'thumb' }}
      />
    );
    expect(screen.getByAltText('thumb')).toBeInTheDocument();
  });

  it('renders a video element for video kind', () => {
    render(
      <MediaPreviewModal
        isOpen
        onClose={() => {}}
        media={{ kind: 'video', url: 'https://x/v.mp4' }}
      />
    );
    expect(screen.getByTestId('video')).toBeInTheDocument();
  });

  it('shows a locked note when ACL denies (no media rendered)', () => {
    render(
      <MediaPreviewModal
        isOpen
        onClose={() => {}}
        allowed={false}
        media={{ kind: 'video', url: 'https://x/v.mp4' }}
      />
    );
    expect(screen.getByRole('note')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.PREVIEW_LOCKED'
    );
    expect(screen.queryByTestId('video')).toBeNull();
  });

  it('shows a locked note when media has no url', () => {
    render(<MediaPreviewModal isOpen onClose={() => {}} media={{ kind: 'image' }} />);
    expect(screen.getByRole('note')).toBeInTheDocument();
  });

  it('renders nothing visible when closed', () => {
    render(
      <MediaPreviewModal
        isOpen={false}
        onClose={() => {}}
        media={{ kind: 'image', url: 'https://x/i.png' }}
      />
    );
    expect(screen.queryByTestId('media-preview')).toBeNull();
  });
});
