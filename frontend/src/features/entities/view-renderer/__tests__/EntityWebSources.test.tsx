/** EntityWebSources — the Sources block on a web-verified entity's page. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const { EntityWebSources } = await import('../EntityWebSources');

const metadata = {
  webSources: [
    {
      url: 'https://www.example.com/about',
      title: 'About Example Bank',
      publishedAt: '2026-03-01T00:00:00Z',
    },
    { url: 'javascript:alert(1)', title: 'Never a link' },
  ],
  webSearchedAt: '2026-11-15T08:00:00Z',
  webClassification: 'organization',
  webConfidence: 0.92,
};

afterEach(cleanup);

describe('EntityWebSources', () => {
  it('renders nothing without sources', () => {
    const { container } = render(<EntityWebSources metadata={{ nickname: 'Ada' }} />);
    expect(container).toBeEmptyDOMElement();
    cleanup();
    const { container: empty } = render(<EntityWebSources metadata={undefined} />);
    expect(empty).toBeEmptyDOMElement();
  });

  it('links each source in a new tab, with the site and publication date', () => {
    render(<EntityWebSources metadata={metadata} entityId="ent-1" />);
    expect(screen.getByText('DETAIL.WEB_SOURCES.TITLE')).toBeInTheDocument();
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', 'https://www.example.com/about');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link.getAttribute('rel')).toContain('noopener');
    expect(link).toHaveAttribute('aria-label', 'DETAIL.WEB_SOURCES.OPEN About Example Bank');
    expect(link).toHaveTextContent('About Example Bank');
    const row = screen.getByTestId('entity-web-sources-row');
    expect(row).toHaveTextContent('example.com');
    expect(row).toHaveTextContent('DETAIL.WEB_SOURCES.PUBLISHED');
  });

  it('never renders a link for a non-http(s) URL', () => {
    render(
      <EntityWebSources
        metadata={{
          webSources: [
            { url: 'javascript:alert(1)', title: 'Script' },
            { url: 'data:text/html,x', title: 'Data' },
          ],
        }}
      />
    );
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.queryByText('Script')).toBeNull();
    expect(screen.queryByText('DETAIL.WEB_SOURCES.TITLE')).toBeNull();
  });

  it('shows the checked-on note only when the search date is known', () => {
    render(<EntityWebSources metadata={metadata} />);
    expect(screen.getByTestId('entity-web-sources-checked-on')).toHaveTextContent(
      'DETAIL.WEB_SOURCES.CHECKED_ON'
    );
    cleanup();
    render(<EntityWebSources metadata={{ webSources: metadata.webSources }} />);
    expect(screen.queryByTestId('entity-web-sources-checked-on')).toBeNull();
  });
});
