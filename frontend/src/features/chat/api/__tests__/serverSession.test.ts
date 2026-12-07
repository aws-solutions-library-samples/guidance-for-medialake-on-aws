/**
 * The interface agent is the system-managed agent in the AgentList, with no
 * fallback; the server session is created once and every run awaits it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const getMock = vi.fn();
const postMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    post: (...a: unknown[]) => postMock(...a),
  },
}));

async function freshClient() {
  vi.resetModules();
  return import('../sessionsClient');
}

const agentList = (items: unknown[]) => ({
  data: { items, pagination: { hasMore: false, pageSize: 20 } },
});
const session = {
  sessionId: 's-1',
  agentId: 'ia',
  title: '',
  status: 'active',
  messageCount: 0,
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
};

describe('getInterfaceAgentId', () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
  });

  it('returns the systemManaged agent from AgentList', async () => {
    getMock.mockResolvedValue(
      agentList([
        { id: 'tenant-agent', displayName: 'Mine', status: 'active', systemManaged: false },
        {
          id: 'm2_dev_interface_agent',
          displayName: 'Interface Agent',
          status: 'active',
          systemManaged: true,
        },
      ])
    );
    const { getInterfaceAgentId } = await freshClient();
    expect(await getInterfaceAgentId()).toBe('m2_dev_interface_agent');
    expect(getMock).toHaveBeenCalledWith('agents');
  });

  it('has no fallback and creates nothing', async () => {
    getMock.mockResolvedValue(
      agentList([{ id: 'tenant-agent', displayName: 'Mine', status: 'active' }])
    );
    const { getInterfaceAgentId } = await freshClient();
    await expect(getInterfaceAgentId()).rejects.toThrow('No interface agent available');
    expect(postMock).not.toHaveBeenCalled();
  });
});

describe('ensureServerSession', () => {
  beforeEach(() => {
    getMock
      .mockReset()
      .mockResolvedValue(
        agentList([
          { id: 'ia', displayName: 'Interface Agent', status: 'active', systemManaged: true },
        ])
      );
    postMock.mockReset().mockResolvedValue({ data: session });
  });

  it('creates the session once however many callers ask', async () => {
    const { ensureServerSession } = await freshClient();
    const a = ensureServerSession('s-1', 'Title');
    const b = ensureServerSession('s-1');
    expect(a).toBe(b);
    await Promise.all([a, b]);
    expect(postMock).toHaveBeenCalledTimes(1);
    expect(postMock).toHaveBeenCalledWith('agents/sessions', {
      agentId: 'ia',
      title: 'Title',
      sessionId: 's-1',
    });
  });

  it('treats an existing session as done', async () => {
    postMock.mockRejectedValue(Object.assign(new Error('exists'), { status: 409 }));
    const { ensureServerSession } = await freshClient();
    await expect(ensureServerSession('s-1')).resolves.toBeUndefined();
  });

  it('retries after a failure instead of caching it', async () => {
    postMock.mockRejectedValueOnce(Object.assign(new Error('boom'), { status: 500 }));
    const { ensureServerSession } = await freshClient();
    await expect(ensureServerSession('s-1')).rejects.toThrow('boom');
    await expect(ensureServerSession('s-1')).resolves.toBeUndefined();
    expect(postMock).toHaveBeenCalledTimes(2);
  });

  it('forgets a session on request', async () => {
    const { ensureServerSession, forgetServerSession } = await freshClient();
    await ensureServerSession('s-1');
    forgetServerSession('s-1');
    await ensureServerSession('s-1');
    expect(postMock).toHaveBeenCalledTimes(2);
  });
});

describe('loadAgUiHistory for a session this tab is creating', () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
  });

  it('reads the messages only after the create has finished', async () => {
    const { ensureServerSession, loadAgUiHistory } = await freshClient();
    const order: string[] = [];
    let finishCreate!: () => void;
    getMock.mockImplementation(async (url: string) => {
      if (url.startsWith('agents?') || url === 'agents') {
        return agentList([{ id: 'ia', systemManaged: true }]);
      }
      order.push(`get ${url}`);
      return { data: { items: [], pagination: { hasMore: false, pageSize: 20 } } };
    });
    postMock.mockImplementation(
      () =>
        new Promise((resolve) => {
          finishCreate = () => {
            order.push('created');
            resolve({ data: session });
          };
        })
    );

    void ensureServerSession('s-1', 'T');
    const history = loadAgUiHistory('s-1');
    await new Promise((r) => setTimeout(r, 0));
    expect(order.filter((o) => o.includes('/messages'))).toEqual([]);

    finishCreate();
    await expect(history).resolves.toEqual([]);
    expect(order).toEqual(['created', 'get agents/sessions/s-1/messages']);
  });

  it('still reads the history when the create failed', async () => {
    const { ensureServerSession, loadAgUiHistory } = await freshClient();
    getMock.mockImplementation(async (url: string) =>
      url.includes('/messages')
        ? { data: { items: [], pagination: { hasMore: false, pageSize: 20 } } }
        : agentList([{ id: 'ia', systemManaged: true }])
    );
    postMock.mockRejectedValue(Object.assign(new Error('boom'), { status: 500 }));
    void ensureServerSession('s-1').catch(() => undefined);
    await expect(loadAgUiHistory('s-1')).resolves.toEqual([]);
    expect(getMock).toHaveBeenCalledWith(expect.stringContaining('/messages'), expect.anything());
  });
});
