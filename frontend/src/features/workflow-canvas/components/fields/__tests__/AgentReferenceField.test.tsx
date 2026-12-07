/** AgentReferenceField: AgentList filtered to active, versioned, not system-managed agents. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return { ...actual, api: { get: (...a: unknown[]) => getMock(...a) } };
});
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { AgentReferenceField } from '../AgentReferenceField';
import { isSelectableAgent } from '@/features/agents/api/agentsApi';

const agent = (over: Record<string, unknown>) => ({
  id: 'a',
  ownerScope: 'tenant',
  displayName: 'A',
  capabilities: [],
  defaultVersion: '1',
  status: 'active',
  systemManaged: false,
  ...over,
});

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

describe('AgentReferenceField', () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it('keeps only active agents with a default version that are not system-managed', () => {
    expect(isSelectableAgent(agent({}) as never)).toBe(true);
    expect(isSelectableAgent(agent({ status: 'draft' }) as never)).toBe(false);
    expect(isSelectableAgent(agent({ defaultVersion: null }) as never)).toBe(false);
    expect(isSelectableAgent(agent({ systemManaged: true }) as never)).toBe(false);
  });

  it('reads GET /agents, not the removed agents/selectable', async () => {
    getMock.mockResolvedValue({
      data: {
        items: [
          agent({ id: 'ok', displayName: 'Tagger' }),
          agent({ id: 'sys', displayName: 'Interface', systemManaged: true }),
        ],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });
    wrap(<AgentReferenceField label="Agent" value="ok" onChange={() => undefined} />);

    expect(await screen.findAllByText('Tagger (1)')).not.toHaveLength(0);
    expect(screen.queryByText('Interface (1)')).not.toBeInTheDocument();
    expect(String(getMock.mock.calls[0][0])).toMatch(/^agents\?pageSize=100/);
  });

  it('says no agent is available when none qualifies', async () => {
    getMock.mockResolvedValue({
      data: {
        items: [agent({ status: 'disabled' })],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });
    wrap(<AgentReferenceField label="Agent" value="" onChange={() => undefined} />);
    expect(await screen.findByText('FORM.AGENT_REFERENCE_UNAVAILABLE')).toBeInTheDocument();
  });
});
