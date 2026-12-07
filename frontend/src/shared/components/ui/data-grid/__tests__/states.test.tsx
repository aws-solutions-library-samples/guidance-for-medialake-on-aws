import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DataGridEmpty, DataGridLoading } from '../components/states';

describe('grid state renderers', () => {
  it('renders the empty state as a status region with content', () => {
    render(<DataGridEmpty />);
    const status = screen.getByRole('status');
    expect(status).toBeInTheDocument();
    expect(status.textContent?.trim().length ?? 0).toBeGreaterThan(0);
  });

  it('renders the loading state as a status region', () => {
    render(<DataGridLoading />);
    expect(screen.getByRole('status')).toBeInTheDocument();
  });
});
