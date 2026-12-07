/**
 * StatusStrip — Component Tests
 *
 * Verifies membership chips render (name resolution with id fallback) and the
 * null-hidden rule: status chips render ONLY when their field is set.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('@/features/collections/api', () => ({
  useCollections: () => ({
    data: [{ collectionId: 'col-1', name: 'Marketing Campaign' }],
  }),
}));

import { StatusStrip } from '../StatusStrip';

afterEach(() => cleanup());

describe('StatusStrip', () => {
  it('renders collection chips with resolved names and id fallback', () => {
    render(<StatusStrip collections={['col-1', 'col-unknown']} projects={['proj-9']} />);

    expect(screen.getByText('Marketing Campaign')).toBeInTheDocument();
    expect(screen.getByText('col-unknown')).toBeInTheDocument(); // honest id fallback
    expect(screen.getByText('proj-9')).toBeInTheDocument();
  });

  it('leaves the status cluster empty when all fields are null (null-hidden rule)', () => {
    render(<StatusStrip collections={[]} projects={[]} status={{}} />);

    expect(screen.queryByText(/EMBARGOED_UNTIL/)).not.toBeInTheDocument();
    expect(screen.queryByText(/UNDER_RIGHTS_CONTRACT/)).not.toBeInTheDocument();
    expect(screen.queryByText(/EXPIRES/)).not.toBeInTheDocument();
  });

  it('renders exactly the chips whose fields are set', () => {
    render(
      <StatusStrip
        collections={[]}
        projects={[]}
        status={{ embargoUntil: '2026-08-15', rightsContract: null, expiresAt: null }}
      />
    );

    expect(screen.getByText(/EMBARGOED_UNTIL 2026-08-15/)).toBeInTheDocument();
    expect(screen.queryByText(/UNDER_RIGHTS_CONTRACT/)).not.toBeInTheDocument();
    expect(screen.queryByText(/EXPIRES/)).not.toBeInTheDocument();
  });
});
