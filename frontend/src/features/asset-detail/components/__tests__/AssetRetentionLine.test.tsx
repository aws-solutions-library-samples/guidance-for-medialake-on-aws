/**
 * AssetRetentionLine — the retention in force for an asset, linked to its connector.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import type { ReactNode } from 'react';
import { render, screen, cleanup } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params }: { children: ReactNode; params: { connectorId: string } }) => (
    <a href={`/settings/connectors/${params.connectorId}`}>{children}</a>
  ),
}));
const connectorMock = vi.fn();
vi.mock('@/features/connectors/api', () => ({
  useConnector: (id: string | undefined, options?: unknown) => connectorMock(id, options),
}));

import { AssetRetentionLine } from '../AssetRetentionLine';

afterEach(() => {
  cleanup();
  connectorMock.mockReset();
});

describe('AssetRetentionLine', () => {
  it('says what is kept and why, and links to the connector', () => {
    connectorMock.mockReturnValue({
      data: {
        connectorId: 'c-1',
        name: 'Archive bucket',
        effectiveVersionRetention: {
          mode: 'match_s3',
          maxVersions: 10,
          source: 's3_days_fallback',
        },
      },
    });
    render(<AssetRetentionLine connectorId="c-1" />);
    expect(screen.getByTestId('asset-retention-line').textContent).toContain(
      'DETAIL.SHELL.FILES.RETENTION_KEEPS 10 · DETAIL.SHELL.FILES.RETENTION_S3_DAYS'
    );
    expect(screen.getByText('Archive bucket').getAttribute('href')).toBe(
      '/settings/connectors/c-1'
    );
  });

  it('renders nothing for an asset no connector discovered', () => {
    connectorMock.mockReturnValue({ data: undefined });
    const { container } = render(<AssetRetentionLine connectorId={null} />);
    expect(container.textContent).toBe('');
  });

  it('renders nothing before the connector has an evaluated policy', () => {
    connectorMock.mockReturnValue({ data: { connectorId: 'c-1', name: 'x' } });
    const { container } = render(<AssetRetentionLine connectorId="c-1" />);
    expect(container.textContent).toBe('');
  });

  it('names a 403 as expected on its connector read: a user without the right sees no line', () => {
    connectorMock.mockReturnValue({ data: undefined });
    render(<AssetRetentionLine connectorId="c-1" />);
    expect(connectorMock).toHaveBeenCalledWith('c-1', { expectedStatuses: [403] });
  });
});
