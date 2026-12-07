/**
 * Breadcrumbs — the parent trail above a page title.
 *
 * Pins the two things that make a trail a trail rather than a row of links: the last
 * crumb is the current page and therefore NOT a link, and the whole thing is a named
 * navigation landmark a screen reader can jump to.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Breadcrumbs } from '../Breadcrumbs';

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    children,
    params,
    search,
    ...rest
  }: {
    to: string;
    children: React.ReactNode;
    params?: Record<string, string>;
    search?: Record<string, string>;
  }) => {
    // Interpolate the way the router would, so a test can assert WHERE a crumb
    // points rather than only that it exists.
    const path = Object.entries(params ?? {}).reduce(
      (acc, [key, value]) => acc.replace(`$${key}`, value),
      to
    );
    const query = new URLSearchParams(search ?? {}).toString();
    return (
      <a href={query ? `${path}?${query}` : path} {...rest}>
        {children}
      </a>
    );
  },
}));

describe('Breadcrumbs', () => {
  it('marks the current page with aria-current', () => {
    render(
      <Breadcrumbs
        items={[{ label: 'Prompts', to: '/workflows/prompts' }, { label: 'Summarize' }]}
      />
    );
    // Set by this component, NOT by React Aria: RAC puts `aria-current` on a
    // crumb's `Link`, and the current-page crumb deliberately has none — so
    // leaving it to RAC left the trail with no current-page marker at all.
    expect(screen.getByText('Summarize')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Prompts' })).not.toHaveAttribute('aria-current');
  });

  it('carries path params into a crumb link', () => {
    render(
      <Breadcrumbs
        items={[
          { label: 'Package', to: '/workflows/templates/$entryId', params: { entryId: 'suite-1' } },
          { label: 'Import' },
        ]}
      />
    );
    expect(screen.getByRole('link', { name: 'Package' })).toHaveAttribute(
      'href',
      '/workflows/templates/suite-1'
    );
  });

  it('carries search params, so a crumb returns to the view it came from', () => {
    render(
      <Breadcrumbs
        items={[
          { label: 'Imports', to: '/workflows/templates', search: { view: 'imports' } },
          { label: 'job-1' },
        ]}
      />
    );
    // A trail crumb that drops the search lands on a different view of the parent
    // than the one the user came through.
    expect(screen.getByRole('link', { name: 'Imports' })).toHaveAttribute(
      'href',
      '/workflows/templates?view=imports'
    );
  });

  it('links every crumb except the current page', () => {
    render(
      <Breadcrumbs
        items={[{ label: 'Prompts', to: '/workflows/prompts' }, { label: 'Summarize transcript' }]}
      />
    );

    expect(screen.getByRole('link', { name: 'Prompts' })).toHaveAttribute(
      'href',
      '/workflows/prompts'
    );
    // The page you are already on is not somewhere to navigate.
    expect(screen.queryByRole('link', { name: 'Summarize transcript' })).not.toBeInTheDocument();
    expect(screen.getByText('Summarize transcript')).toBeInTheDocument();
  });

  it('is a navigation landmark with an accessible name', () => {
    render(
      <Breadcrumbs items={[{ label: 'Teams', to: '/settings/teams' }, { label: 'Editors' }]} />
    );
    // Without a name, a user tabbing landmarks hears only "navigation".
    expect(screen.getByRole('navigation', { name: 'Breadcrumbs' })).toBeInTheDocument();
  });

  it('takes a caller-supplied landmark name', () => {
    render(<Breadcrumbs items={[{ label: 'Teams' }]} aria-label="Team hierarchy" />);
    expect(screen.getByRole('navigation', { name: 'Team hierarchy' })).toBeInTheDocument();
  });

  it('hides the separators from assistive tech', () => {
    const { container } = render(
      <Breadcrumbs items={[{ label: 'A', to: '/a' }, { label: 'B', to: '/b' }, { label: 'C' }]} />
    );
    // Two crumbs' worth of separators for three crumbs, and none of them announced.
    const hidden = container.querySelectorAll('[aria-hidden="true"]');
    expect(hidden).toHaveLength(2);
  });

  it('renders a single crumb without a separator', () => {
    const { container } = render(<Breadcrumbs items={[{ label: 'Teams' }]} />);
    expect(container.querySelectorAll('[aria-hidden="true"]')).toHaveLength(0);
  });
});
