/**
 * HelpLayout — chapter navigation reaches every page on every viewport.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const navigate = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params, ...rest }: { children: React.ReactNode; params?: unknown }) => (
    <a href={`/help/${(params as { _splat?: string })?._splat ?? ''}`} {...rest}>
      {children}
    </a>
  ),
  Outlet: () => <div data-testid="outlet" />,
  useNavigate: () => navigate,
  useParams: () => ({ _splat: '03-understanding-nodes' }),
  useLocation: ({ select }: { select: (l: { pathname: string }) => unknown }) =>
    select({ pathname: '/help/03-understanding-nodes' }),
}));
vi.mock('@tanstack/react-query', () => ({
  useQuery: () => ({ data: { '03-understanding-nodes': 'Understanding nodes' } }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { HelpLayout } from '../components/HelpLayout';

describe('HelpLayout', () => {
  it('marks the current chapter for assistive tech and offers a select for small screens', () => {
    render(<HelpLayout />);
    const active = screen
      .getAllByRole('link')
      .find((a) => a.getAttribute('aria-current') === 'page');
    expect(active).toHaveTextContent('Understanding nodes');

    const select = screen.getByRole('combobox') as HTMLSelectElement;
    expect(select.value).toBe('03-understanding-nodes');
    fireEvent.change(select, { target: { value: '10-node-reference/index' } });
    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ params: { _splat: '10-node-reference/index' } })
    );
  });
});
