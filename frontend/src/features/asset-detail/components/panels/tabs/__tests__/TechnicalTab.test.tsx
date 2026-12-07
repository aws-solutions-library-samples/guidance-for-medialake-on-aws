/**
 * TechnicalTab — Component Tests
 *
 * Verifies the nested technical layout (PanelSection > PanelSubSection >
 * SpecGrid), value rendering, and that Media Specifications only appear when
 * media metadata is present.
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { TechnicalTab } from '../TechnicalTab';
import type { TechnicalMetadata } from '../../../../types';

const base: TechnicalMetadata = {
  file: {
    filename: 'clip.mp4',
    mimeType: 'video/mp4',
    size: 1024,
    checksum: 'sha256-abc123',
    uploadedAt: '2024-01-01T00:00:00Z',
  },
  administrative: {
    owner: 'owner-user',
    createdBy: 'creator-user',
    modifiedBy: 'modifier-user',
    createdAt: '2024-01-01T00:00:00Z',
    updatedAt: '2024-01-02T00:00:00Z',
  },
};

const withMedia: TechnicalMetadata = {
  ...base,
  media: {
    duration: 120,
    width: 1920,
    height: 1080,
    frameRate: 30,
    codec: 'H.264',
    bitrate: 5_000_000,
    aspectRatio: '16:9',
  },
};

afterEach(() => {
  cleanup();
});

describe('TechnicalTab', () => {
  it('renders the technical section with file information', () => {
    render(<TechnicalTab metadata={base} />);

    expect(screen.getByText('PANEL.TECHNICAL_DETAILS')).toBeInTheDocument();
    expect(screen.getByText('METADATA.SECTIONS.FILE_INFORMATION')).toBeInTheDocument();
    expect(screen.getByText('clip.mp4')).toBeInTheDocument();
    expect(screen.getByText('video/mp4')).toBeInTheDocument();
    expect(screen.getByText('sha256-abc123')).toBeInTheDocument();
  });

  it('renders media specifications when media is present', () => {
    render(<TechnicalTab metadata={withMedia} />);

    expect(screen.getByText('METADATA.SECTIONS.MEDIA_SPECIFICATIONS')).toBeInTheDocument();
    expect(screen.getByText('H.264')).toBeInTheDocument();
    expect(screen.getByText('16:9')).toBeInTheDocument();
    expect(screen.getByText('1920 × 1080')).toBeInTheDocument();
  });

  it('omits media specifications when there is no media metadata', () => {
    render(<TechnicalTab metadata={base} />);

    expect(screen.queryByText('METADATA.SECTIONS.MEDIA_SPECIFICATIONS')).not.toBeInTheDocument();
  });

  it('renders timestamps and administrative subsections', () => {
    render(<TechnicalTab metadata={base} />);

    expect(screen.getByText('METADATA.SECTIONS.TIMESTAMPS')).toBeInTheDocument();
    expect(screen.getByText('METADATA.SECTIONS.ADMINISTRATIVE')).toBeInTheDocument();
    expect(screen.getByText('owner-user')).toBeInTheDocument();
    expect(screen.getByText('creator-user')).toBeInTheDocument();
  });
});
