/**
 * PageHeader — the shared page title block.
 *
 * Pins the decisions that were drifting across 62 hand-rolled headers: the count is
 * part of the accessible heading rather than a detached span, "+" appears only while
 * more pages remain, and the optional slots stay out of the DOM when unused so a
 * section page is not a list page with empty holes in it.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { PageHeader } from '../PageHeader';

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children, ...rest }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...rest}>
      {children}
    </a>
  ),
}));

describe('PageHeader', () => {
  it('renders the title as the page h1', () => {
    render(<PageHeader title="Pipelines" />);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Pipelines');
  });

  it('keeps the count OUT of the heading name, so the h1 still matches the nav link', () => {
    // The heading a user lands on should read like the link that got them there, and
    // should not change as pages load. The count is adjacent text instead.
    render(<PageHeader title="Pipelines" count={{ loaded: 9, hasMore: false }} />);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Pipelines$/);
    expect(screen.getByText('(9)')).toBeInTheDocument();
  });

  it('marks the count as approximate while more pages remain', () => {
    // Cursor-paged lists have no tenant-wide total, so a bare "9" would claim a
    // number nobody has.
    render(<PageHeader title="Users" count={{ loaded: 9, hasMore: true }} />);
    expect(screen.getByText('(9+)')).toBeInTheDocument();
  });

  it('omits the count entirely at zero rather than showing "(0)"', () => {
    // An empty list already says it is empty; "(0)" beside the title is noise, and
    // during the first load it would be actively wrong.
    render(<PageHeader title="Users" count={{ loaded: 0, hasMore: false }} />);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Users$/);
    expect(screen.queryByText('(0)')).not.toBeInTheDocument();
  });

  it('renders a description when given one, and nothing when not', () => {
    const { rerender } = render(<PageHeader title="Users" description="Manage accounts" />);
    expect(screen.getByText('Manage accounts')).toBeInTheDocument();

    rerender(<PageHeader title="Users" />);
    expect(screen.queryByText('Manage accounts')).not.toBeInTheDocument();
  });

  it('renders the actions slot, and no action container without one', () => {
    const { container, rerender } = render(
      <PageHeader title="Users" actions={<button type="button">Create user</button>} />
    );
    expect(screen.getByRole('button', { name: 'Create user' })).toBeInTheDocument();

    rerender(<PageHeader title="Users" />);
    // A section page should not carry an empty flex container where actions would go.
    // wrapper + title column + title row.
    expect(container.querySelectorAll('div')).toHaveLength(3);
  });

  it('renders a back link above the title for detail pages', () => {
    render(<PageHeader title="Editors" back={{ to: '/settings/teams', label: 'Teams' }} />);
    expect(screen.getByRole('link', { name: 'Teams' })).toHaveAttribute('href', '/settings/teams');
  });

  it('renders a badge beside the title, not inside the heading', () => {
    render(<PageHeader title="Editors" badge={<span>Active</span>} />);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Editors$/);
    expect(screen.getByText('Active')).toBeInTheDocument();
  });

  it('aligns to the top and wraps, so a long title cannot squash the action', () => {
    // `items-center` drifts the button off the title baseline once the description
    // wraps; without `flex-wrap` a narrow viewport compresses the button instead of
    // moving it to its own line. Both were wrong on the users and teams pages.
    const { container } = render(<PageHeader title="Users" />);
    expect(container.firstElementChild).toHaveClass('items-start', 'flex-wrap');
  });

  it('wraps the badge under the title instead of truncating the title to make room', () => {
    // On a phone a detail page's two chips kept their width and the truncating h1 took the
    // loss: "video" rendered as "v…".
    render(<PageHeader title="video" badge={<span>Derived</span>} />);
    const heading = screen.getByRole('heading', { level: 1 });
    expect(heading.parentElement).toHaveClass('flex-wrap');
    expect(heading).toHaveClass('max-w-full');
  });
});
