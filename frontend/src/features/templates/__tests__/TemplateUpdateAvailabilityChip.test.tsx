/**
 * The shared currency renderings.
 *
 * The chip's contract is mostly about absence: no chip unless the server said
 * `update_available`, no update control ever, and a glyph that keeps it apart
 * from the deprecated badge on the shared warning tier.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { UpdateAvailabilityItem } from '../api/updateAvailability';
import {
  TemplateVersionCell,
  UpdateAvailableChip,
} from '../components/TemplateUpdateAvailabilityChip';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params?.version ? `${key}:${params.version}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// The detail variant wraps the chip in a router Link; a stub keeps the test
// focused on what the component promises (an anchor with the right target).
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    search,
    children,
    ...rest
  }: {
    to: string;
    params?: Record<string, string>;
    search?: Record<string, string>;
    children: React.ReactNode;
  } & Record<string, unknown>) => (
    <a
      href={`${to}${params ? `/${Object.values(params).join('/')}` : ''}${
        search ? `?${new URLSearchParams(search)}` : ''
      }`}
      {...rest}
    >
      {children}
    </a>
  ),
}));

function item(overrides: Partial<UpdateAvailabilityItem> = {}): UpdateAvailabilityItem {
  return {
    destination: 'pipelines',
    runtimeResourceId: 'pipe-1',
    status: 'update_available',
    importedVersion: '1.0.0',
    newestVisibleVersion: '1.2.0',
    entry: { plane: 'package', entryId: 'pkg-1' },
    ...overrides,
  };
}

describe('UpdateAvailableChip', () => {
  it('renders the warning-tier chip with a literal label and a glyph', () => {
    const { container } = render(<UpdateAvailableChip surface="row" item={item()} />);
    const chip = container.querySelector('[data-currency-chip="row"]');
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toContain('templates:CURRENCY.UPDATE_AVAILABLE:1.2.0');
    // Colour is never the only channel: a glyph rides along, aria-hidden
    // because the literal label already says it.
    expect(chip!.querySelector('svg')).not.toBeNull();
    expect(chip!.querySelector('svg')!.getAttribute('aria-hidden')).toBe('true');
  });

  it.each([
    ['current', item({ status: 'current', newestVisibleVersion: undefined })],
    ['no_lineage', item({ status: 'no_lineage', newestVisibleVersion: undefined })],
    ['source_unavailable', item({ status: 'source_unavailable', newestVisibleVersion: undefined })],
    ['undefined', undefined],
  ] as const)(
    'renders NOTHING for %s — absence is the other half of the signal',
    (_name, value) => {
      const { container } = render(<UpdateAvailableChip surface="row" item={value} />);
      expect(container.innerHTML).toBe('');
    }
  );

  it('offers no update control on any surface', () => {
    render(
      <>
        <UpdateAvailableChip surface="row" item={item()} />
        <UpdateAvailableChip surface="detail" item={item()} />
      </>
    );
    // A link to READ the source entry is allowed; a button to ACT is not —
    // acting on a newer version is a fresh import until the update planner.
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('the detail surface links to the source entry catalog detail', () => {
    render(<UpdateAvailableChip surface="detail" item={item()} />);
    const link = screen.getByRole('link');
    expect(link.getAttribute('href')).toBe('/workflows/templates/$entryId/pkg-1?plane=package');
  });

  it('an internal-template source links to the catalog index (no detail page yet)', () => {
    render(
      <UpdateAvailableChip
        surface="detail"
        item={item({ entry: { plane: 'internal_template', entryId: 'tpl-1' } })}
      />
    );
    expect(screen.getByRole('link').getAttribute('href')).toBe('/workflows/templates');
  });

  it('the row surface never renders a link — the row already owns navigation', () => {
    render(<UpdateAvailableChip surface="row" item={item()} />);
    expect(screen.queryByRole('link')).toBeNull();
  });
});

describe('TemplateVersionCell', () => {
  it('shows the available version on a secondary line beneath the imported version', () => {
    const { container } = render(<TemplateVersionCell item={item()} />);
    const monos = container.querySelectorAll('.font-mono');
    expect(monos.length).toBe(2);
    expect(monos[0].textContent).toBe('1.0.0');
    expect(monos[1].textContent).toContain('1.2.0');
    expect(monos[0].parentElement).toHaveClass('flex-col', 'text-center');
    expect(monos[0]).toHaveClass('whitespace-nowrap');
    expect(monos[1]).toHaveClass('whitespace-nowrap');
  });

  it('shows only the imported version when current', () => {
    const { container } = render(
      <TemplateVersionCell item={item({ status: 'current', newestVisibleVersion: undefined })} />
    );
    const monos = container.querySelectorAll('.font-mono');
    expect(monos.length).toBe(1);
    expect(monos[0].textContent).toBe('1.0.0');
  });

  it('renders the labelled em-dash for a row with no template lineage', () => {
    render(
      <TemplateVersionCell
        item={item({ status: 'no_lineage', importedVersion: undefined, entry: undefined })}
      />
    );
    // The dash is decoration (hidden from the tree); "none" carries the meaning.
    expect(screen.getByText('—')).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByText('templates:CATALOG.NONE')).toHaveClass('sr-only');
  });

  it('renders the em-dash while currency is still loading', () => {
    render(<TemplateVersionCell item={undefined} />);
    expect(screen.getByText('—')).toBeInTheDocument();
  });
});

describe('where the nudge leads', () => {
  it('routes to the update when the server named the import that created it', () => {
    // The chip's only click-through used to be the catalog, whose one button is a fresh
    // *import* — which produces a second independent resource and leaves this one flagged
    // out of date permanently (AR31). Pointing every user at the wrong remedy.
    render(
      <UpdateAvailableChip
        surface="detail"
        item={{
          destination: 'pipelines',
          runtimeResourceId: 'pl-1',
          status: 'update_available',
          importedVersion: '1.0.0',
          newestVisibleVersion: '2.0.0',
          entry: { plane: 'package', entryId: 'pkg-1' },
          sourceJobId: 'job-7',
        }}
      />
    );
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', expect.stringContaining('job-7'));
    expect(link).toHaveAccessibleName(expect.stringContaining('UPDATE_TO_VERSION'));
  });

  it('falls back to the source entry when there is no import to update', () => {
    // Honest: there is nothing to update *from*, so the entry is the only place the
    // newer version can be acted on at all.
    render(
      <UpdateAvailableChip
        surface="detail"
        item={{
          destination: 'pipelines',
          runtimeResourceId: 'pl-1',
          status: 'update_available',
          importedVersion: '1.0.0',
          newestVisibleVersion: '2.0.0',
          entry: { plane: 'package', entryId: 'pkg-1' },
        }}
      />
    );
    expect(screen.getByRole('link')).toHaveAttribute('href', expect.stringContaining('pkg-1'));
  });
});
