/**
 * Template version currency on the prompt detail page.
 *
 * A prompt this tenant imported from a template answers the same "a newer version
 * exists" question a pipeline does, and it was only ever answered on the two pipeline
 * surfaces — so a user looking at an imported prompt had no way to learn it was out of
 * date. These tests hold the wiring: the reference the page asks about, and what it
 * renders for each answer.
 *
 * Scoped to currency deliberately. The rest of the page — draft editor, versions
 * drawer, lifecycle dialogs — has its own coverage, and pulling all of it into this
 * file would make an unrelated change fail here.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockI18n = () => ({
  t: (key: string, params?: Record<string, unknown>) =>
    params ? `${key}:${JSON.stringify(params)}` : key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
});
vi.mock('@/i18n', () => ({ useI18n: () => mockI18n() }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => mockI18n() }));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  // The chip's detail variant wraps itself in a Link to the source entry.
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}));

// The hook is the templates feature's contract and is tested there; the CHIP renders
// real, so this suite holds what the page actually shows.
const mockUseTemplateUpdateAvailability = vi.fn();
vi.mock('@/features/templates/api/updateAvailability', () => ({
  useTemplateUpdateAvailability: (...args: unknown[]) => mockUseTemplateUpdateAvailability(...args),
  updateAvailabilityKeyOf: (ref: { destination: string; runtimeResourceId: string }) =>
    `${ref.destination}:${ref.runtimeResourceId}`,
}));

const PROMPT = {
  promptId: 'p-1',
  name: 'Review Summary',
  description: '',
  status: 'active' as const,
  archived: false,
  promptType: 'standard' as const,
  slug: 'review-summary',
  labels: { latest: '1.0.0' },
  owner: 'user-1',
  latestVersion: '1.0.0',
  updatedAt: '2026-07-30T14:55:00Z',
};

vi.mock('../api', () => ({
  usePrompt: () => ({ data: PROMPT, isLoading: false, error: null }),
  useUpdatePrompt: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useArchivePrompt: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRestorePrompt: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock('../hooks/usePromptPermissions', () => ({
  usePromptPermissions: () => ({ canEdit: true, canDelete: true }),
}));

// Everything below the header has its own suites.
vi.mock('../components/EditorTab', () => ({ EditorTab: () => null }));
vi.mock('../components/UsageTab', () => ({ UsageTab: () => null }));
vi.mock('../components/VersionsTab', () => ({ VersionsTab: () => null }));
vi.mock('../components/SourceDialog', () => ({ SourceDialog: () => null }));
vi.mock('../components/EditMetadataDialog', () => ({ EditMetadataDialog: () => null }));
vi.mock('../components/ArchivePromptDialog', () => ({ ArchivePromptDialog: () => null }));

vi.mock('framer-motion', () => ({
  motion: {
    div: ({ children, ...props }: Record<string, unknown>) => (
      <div {...props}>{children as React.ReactNode}</div>
    ),
  },
}));

import { PromptDetailPage } from '../PromptDetailPage';

const UPDATE_AVAILABLE = {
  'prompts:p-1': {
    destination: 'prompts',
    runtimeResourceId: 'p-1',
    status: 'update_available',
    importedVersion: '1.0.0',
    newestVisibleVersion: '1.3.1',
    entry: { plane: 'package', entryId: 'sports-review-suite' },
  },
};

describe('prompt detail — template version currency', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseTemplateUpdateAvailability.mockReturnValue({ data: undefined });
  });

  it('asks about this prompt by its runtime id', () => {
    render(<PromptDetailPage promptId="p-1" />);
    // `prompts` is the destination name the import engine records lineage under, and
    // the prompt id IS the runtime resource id. Get either wrong and the chip simply
    // never appears — silently, which is why this is asserted rather than assumed.
    expect(mockUseTemplateUpdateAvailability).toHaveBeenCalledWith([
      { destination: 'prompts', runtimeResourceId: 'p-1' },
    ]);
  });

  it('shows the nudge when the source template has a newer version', () => {
    mockUseTemplateUpdateAvailability.mockReturnValue({ data: UPDATE_AVAILABLE });
    const { container } = render(<PromptDetailPage promptId="p-1" />);
    expect(container.querySelector('[data-currency-chip="detail"]')).not.toBeNull();
  });

  it('links the nudge through to the source entry rather than offering an update', () => {
    // There is no update control anywhere: acting on a newer version is a fresh
    // import until the upgrade planner ships (AR31).
    mockUseTemplateUpdateAvailability.mockReturnValue({ data: UPDATE_AVAILABLE });
    const { container } = render(<PromptDetailPage promptId="p-1" />);
    const link = container.querySelector('[data-currency-chip="detail"]')?.closest('a');
    expect(link).not.toBeNull();
    expect(link?.getAttribute('href')).toBe('/workflows/templates/$entryId');
  });

  it('shows nothing when the prompt is current', () => {
    mockUseTemplateUpdateAvailability.mockReturnValue({
      data: {
        'prompts:p-1': {
          destination: 'prompts',
          runtimeResourceId: 'p-1',
          status: 'current',
          importedVersion: '1.3.1',
        },
      },
    });
    const { container } = render(<PromptDetailPage promptId="p-1" />);
    // Absence is the other half of the signal — no calm-grey "up to date" badge.
    expect(container.querySelector('[data-currency-chip]')).toBeNull();
  });

  it('shows nothing for a hand-authored prompt with no lineage', () => {
    mockUseTemplateUpdateAvailability.mockReturnValue({
      data: {
        'prompts:p-1': { destination: 'prompts', runtimeResourceId: 'p-1', status: 'no_lineage' },
      },
    });
    const { container } = render(<PromptDetailPage promptId="p-1" />);
    expect(container.querySelector('[data-currency-chip]')).toBeNull();
  });

  it('still renders the page when the currency call fails', () => {
    // A user without templates:read gets a 403 here. The prompt page is not the
    // templates page and must not depend on it.
    mockUseTemplateUpdateAvailability.mockReturnValue({ data: undefined, isError: true });
    render(<PromptDetailPage promptId="p-1" />);
    expect(screen.getByText('Review Summary')).toBeInTheDocument();
  });
});
