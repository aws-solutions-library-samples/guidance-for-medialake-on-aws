/**
 * The installed view: one row per installation, and an uninstall that confirms first.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const i18nStub = {
  t: (key: string, vars?: Record<string, unknown>) =>
    vars ? `${key}:${JSON.stringify(vars)}` : key,
  currentLanguage: 'en',
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));
vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: unknown) => (value ? `fmt:${String(value)}` : ''),
}));

const listQuery = vi.fn();
const uninstallMutate = vi.fn();
vi.mock('../api/installations', () => ({
  useInstallations: () => listQuery(),
  useUninstall: () => ({ mutate: uninstallMutate, isPending: false, isError: false }),
}));

import { InstallationsView } from '../components/InstallationsView';
import type { Installation } from '../types';

function installation(over: Partial<Installation> = {}): Installation {
  return {
    installation: 'package:news-persona-package',
    plane: 'package',
    entryId: 'news-persona-package',
    version: '1.0.0',
    state: 'installed',
    installed: true,
    liveResourceCount: 12,
    destinations: ['schemas', 'pipelines'],
    systemInstalled: false,
    lastJobId: 'job-1',
    lastImportedAt: '2026-10-01T10:00:00Z',
    updatedAt: '2026-10-01T10:00:00Z',
    ...over,
  };
}

beforeEach(() => {
  listQuery.mockReset();
  uninstallMutate.mockReset();
  navigateMock.mockReset();
});

describe('the installed view', () => {
  it('lists each installation with its version and resource count', () => {
    listQuery.mockReturnValue({ data: [installation()], isLoading: false, isError: false });
    render(<InstallationsView />);
    expect(screen.getByText('news-persona-package@1.0.0')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
  });

  it('says when nothing is installed', () => {
    listQuery.mockReturnValue({ data: [], isLoading: false, isError: false });
    render(<InstallationsView />);
    expect(screen.getByText('templates:INSTALLATIONS_VIEW.EMPTY_TITLE')).toBeInTheDocument();
  });

  it('confirms before uninstalling, and explains what is kept', async () => {
    const user = userEvent.setup();
    listQuery.mockReturnValue({ data: [installation()], isLoading: false, isError: false });
    render(<InstallationsView />);

    await user.click(screen.getByRole('button', { name: /actions/i }));
    await user.click(await screen.findByText('templates:INSTALLATIONS_VIEW.UNINSTALL'));

    const dialog = await screen.findByRole('dialog');
    expect(
      within(dialog).getByText('templates:INSTALLATIONS_VIEW.CONFIRM_SHARED')
    ).toBeInTheDocument();
    expect(uninstallMutate).not.toHaveBeenCalled();

    await user.click(within(dialog).getByText('templates:INSTALLATIONS_VIEW.CONFIRM'));
    expect(uninstallMutate).toHaveBeenCalledWith(
      { plane: 'package', entryId: 'news-persona-package' },
      expect.any(Object)
    );
  });
});
