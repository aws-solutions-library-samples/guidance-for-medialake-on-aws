/**
 * UploadAccessControl — admins choose who may upload to a target.
 *
 * Open is the default; restricted limits it to the granted users and teams;
 * closed blocks everyone. Only holders of `manage UploadTarget`
 * (`uploads.aliases:manage`) see the control.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockCan = vi.fn();
const mockMutate = vi.fn();
const mockAccess = vi.fn();
const mockAliases = vi.fn();

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: (...args: unknown[]) => mockCan(...args) }),
}));
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('../../hooks/useUploadTargets', () => ({
  useUploadAccess: (...args: unknown[]) => mockAccess(...args),
  useSetUploadAccess: () => ({ mutate: mockMutate, isPending: false }),
  useConnectorAliases: (...args: unknown[]) => mockAliases(...args),
}));

import { ConnectorAliasesAccess, UploadAccessControl } from '../UploadAccessControl';

const TARGET = { type: 'connector' as const, id: 'c-1' };

describe('UploadAccessControl', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCan.mockReturnValue(true);
    mockAccess.mockReturnValue({ isLoading: false, data: { mode: 'open', users: [], teams: [] } });
  });

  it('is hidden from people who cannot manage upload targets', () => {
    mockCan.mockReturnValue(false);
    const { container } = render(<UploadAccessControl target={TARGET} />);
    expect(container).toBeEmptyDOMElement();
    expect(mockCan).toHaveBeenCalledWith('manage', 'UploadTarget');
  });

  it('shows the current mode and offers open, restricted and closed', () => {
    render(<UploadAccessControl target={TARGET} />);
    const select = screen.getByRole('combobox', { name: 'UPLOAD_ACCESS.LABEL' });
    expect((select as HTMLSelectElement).value).toBe('open');
    expect(Array.from((select as HTMLSelectElement).options).map((o) => o.value)).toEqual([
      'open',
      'restricted',
      'closed',
    ]);
    expect(screen.getByText('UPLOAD_ACCESS.HELP.OPEN')).toBeInTheDocument();
  });

  it('closes a target', () => {
    render(<UploadAccessControl target={TARGET} />);
    fireEvent.change(screen.getByRole('combobox', { name: 'UPLOAD_ACCESS.LABEL' }), {
      target: { value: 'closed' },
    });
    expect(mockMutate.mock.calls[0][0]).toBe('closed');
  });
});

describe('ConnectorAliasesAccess', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCan.mockReturnValue(true);
    mockAccess.mockReturnValue({
      isLoading: false,
      data: { mode: 'closed', users: [], teams: [] },
    });
  });

  it("gives each of the connector's aliases its own control", () => {
    mockAliases.mockReturnValue({
      data: [
        { aliasId: 'a-1', displayName: 'Intake', connectorId: 'c-1', destinationPrefix: 'p/' },
      ],
    });
    render(<ConnectorAliasesAccess connectorId="c-1" />);
    expect(screen.getByText('Intake')).toBeInTheDocument();
    expect(mockAccess).toHaveBeenCalledWith({ type: 'alias', id: 'a-1' }, true);
  });

  it('renders nothing when the connector has no aliases', () => {
    mockAliases.mockReturnValue({ data: [] });
    const { container } = render(<ConnectorAliasesAccess connectorId="c-1" />);
    expect(container).toBeEmptyDOMElement();
  });
});
