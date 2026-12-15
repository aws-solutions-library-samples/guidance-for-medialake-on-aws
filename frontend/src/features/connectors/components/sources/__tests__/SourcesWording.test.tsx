/**
 * The Sources tab's wording follows the connector type's page: Box says watched folders and
 * has no live-source columns; a TAMS or unknown type keeps today's wording and columns.
 */
import { cleanup, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const sources = [
  {
    sourceRef: '123',
    label: 'Marketing',
    status: 'watching',
    liveness: undefined,
    observedAt: '2026-12-09T12:00:00Z',
    succeededAt: '2026-12-09T12:00:00Z',
  },
];

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('../../../api/sources', () => ({
  useConnectorSources: () => ({ data: sources, isLoading: false, isError: false }),
  useTriggerSourceSync: () => ({ mutate: vi.fn(), isPending: false }),
  useUnwatchSource: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('../../../api/eventPackage', () => ({ useEventPackageState: () => ({}) }));
vi.mock('../sourceAssetProgress', () => ({
  derivationIntervalSeconds: () => null,
  eventsWaiting: () => false,
  useSourceAssetProgress: () => ({}),
}));
vi.mock('../AddSourceDialog', () => ({ AddSourceDialog: () => null }));

import { ConnectorSourcesSection } from '../ConnectorSourcesSection';

afterEach(cleanup);

describe('ConnectorSourcesSection wording', () => {
  it('words a Box connector as watched folders, with no live-source columns', () => {
    render(<ConnectorSourcesSection connectorId="c1" connectorType="box" canSyncSources />);

    expect(screen.getByText('CONNECTORS.BOX.SOURCES.TITLE')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.BOX.SOURCES.DESC')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.BOX.SOURCES.ADD')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.BOX.SOURCES.COL_FOLDER')).toBeInTheDocument();
    expect(screen.queryByText('CONNECTORS.SOURCES.DESC')).toBeNull();
    for (const column of ['COL_HEAD', 'COL_LAG', 'COL_DERIVED', 'COL_ANALYSED', 'COL_STATE']) {
      expect(screen.queryByText(`CONNECTORS.SOURCES.${column}`)).toBeNull();
    }
    expect(screen.getByText('CONNECTORS.SOURCES.COL_OBSERVED')).toBeInTheDocument();
    // The per-folder sync stays.
    expect(screen.getByTestId('connector-source-sync-btn')).toBeInTheDocument();
  });

  it.each(['tams', 's3', undefined])('keeps the live-source wording for %s', (type) => {
    render(<ConnectorSourcesSection connectorId="c1" connectorType={type} />);

    expect(screen.getByText('CONNECTORS.SOURCES.TITLE')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.SOURCES.DESC')).toBeInTheDocument();
    for (const column of ['COL_HEAD', 'COL_LAG', 'COL_DERIVED', 'COL_ANALYSED', 'COL_STATE']) {
      expect(screen.getByText(`CONNECTORS.SOURCES.${column}`)).toBeInTheDocument();
    }
  });
});
