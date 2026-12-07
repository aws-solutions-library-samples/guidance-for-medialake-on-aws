/**
 * SpecGrid — Component Tests
 *
 * Verifies label/value rendering, empty-value placeholder handling, and
 * semantic definition-list markup.
 */

import { describe, it, expect, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

import { SpecGrid } from '../SpecGrid';

afterEach(() => {
  cleanup();
});

describe('SpecGrid', () => {
  it('renders label/value pairs', () => {
    render(
      <SpecGrid
        items={[
          { label: 'Codec', value: 'H.264' },
          { label: 'Resolution', value: '1920x1080' },
        ]}
      />
    );

    expect(screen.getByText('Codec')).toBeInTheDocument();
    expect(screen.getByText('H.264')).toBeInTheDocument();
    expect(screen.getByText('Resolution')).toBeInTheDocument();
    expect(screen.getByText('1920x1080')).toBeInTheDocument();
  });

  it('renders the placeholder for empty values', () => {
    render(
      <SpecGrid
        items={[
          { label: 'Codec', value: '' },
          { label: 'Bitrate', value: null },
          { label: 'FPS', value: undefined },
        ]}
        placeholder="N/A"
      />
    );

    expect(screen.getAllByText('N/A')).toHaveLength(3);
  });

  it('defaults the placeholder to an em dash', () => {
    render(<SpecGrid items={[{ label: 'Codec', value: '   ' }]} />);

    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('renders a definition list with dt/dd pairs', () => {
    const { container } = render(<SpecGrid items={[{ label: 'Owner', value: 'user-1' }]} />);

    expect(container.querySelector('dl')).toBeInTheDocument();
    expect(container.querySelectorAll('dt')).toHaveLength(1);
    expect(container.querySelectorAll('dd')).toHaveLength(1);
  });

  it('renders ReactNode values', () => {
    render(
      <SpecGrid items={[{ label: 'Status', value: <span data-testid="badge">Active</span> }]} />
    );

    expect(screen.getByTestId('badge')).toBeInTheDocument();
  });

  it('renders nothing but an empty list when items is empty', () => {
    const { container } = render(<SpecGrid items={[]} />);

    expect(container.querySelector('dl')).toBeInTheDocument();
    expect(container.querySelectorAll('dt')).toHaveLength(0);
  });
});
