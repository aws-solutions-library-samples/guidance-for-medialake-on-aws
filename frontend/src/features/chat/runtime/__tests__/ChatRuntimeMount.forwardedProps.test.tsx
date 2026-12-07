/**
 * ChatRuntimeMount — `getForwardedProps` must be a stable accessor.
 *
 * The agent reads forwarded props lazily, at run time. Its identity never needs
 * to change when the asset bin changes, yet `getForwardedProps` was re-created
 * whenever `useContextPayload` returned a new builder (every bin add/remove),
 * and every mounted SessionRuntimeHost then rebuilt its MediaLakeAgUiAgent and
 * re-subscribed its run notifiers. The accessor must stay stable while still
 * returning the latest payload.
 */
import { useState } from 'react';
import { act, render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const captured: Array<(threadId?: string) => Record<string, unknown>> = [];
let setBin: (n: number) => void = () => {};

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({ getAccessToken: () => Promise.resolve('tok') }),
}));
vi.mock('../../store', () => ({ useActiveSessionId: () => 's-1' }));
// A user who may use the assistant; the denied path is in ChatRuntimeMount.access.test.tsx.
vi.mock('../../hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('../../hooks/useContextPayload', () => ({
  // A new builder identity on every bin change, as the real hook produces.
  useContextPayload: () => {
    const [bin, set] = useState(0);
    setBin = set;
    return (mentions: unknown[] = []) => ({
      assetBin: { count: bin },
      activePageContext: { type: 'dashboard' },
      ...(mentions.length ? { mentionedEntities: mentions } : {}),
    });
  },
}));
vi.mock('../ChatRuntimeProvider', () => ({
  ChatRuntimeProvider: (props: {
    getForwardedProps: (threadId?: string) => Record<string, unknown>;
    children: unknown;
  }) => {
    captured.push(props.getForwardedProps);
    return null;
  },
  loadInterfaceAgentRuntimeConfig: () =>
    Promise.resolve({ region: 'r', runtimeArn: 'a', qualifier: 'q' }),
  readCachedRuntimeConfig: () => ({ region: 'r', runtimeArn: 'a', qualifier: 'q' }),
  isRuntimeConfigCached: () => true,
}));

import { ChatRuntimeMount } from '../ChatRuntimeMount';
import { stageRunContext } from '../../store/runContext';

describe('ChatRuntimeMount getForwardedProps', () => {
  it('keeps one accessor identity across bin changes and returns the latest payload', async () => {
    render(
      <ChatRuntimeMount>
        <div />
      </ChatRuntimeMount>
    );
    await act(async () => {});
    const first = captured[captured.length - 1];
    expect(first().assetBin).toEqual({ count: 0 });

    await act(async () => setBin(2));
    const latest = captured[captured.length - 1];
    expect(latest).toBe(first);
    expect(latest().assetBin).toEqual({ count: 2 });
  });

  it("carries the prompt dock's choice on that session's next run only", async () => {
    render(
      <ChatRuntimeMount>
        <div />
      </ChatRuntimeMount>
    );
    await act(async () => {});
    const get = captured[captured.length - 1];
    const mention = { type: 'asset', key: 'title', value: 'A', id: 'a-1', displayValue: 'A' };
    stageRunContext('s-9', { mentions: [mention], omitPageContext: true });

    expect(get('s-other').mentionedEntities).toBeUndefined();
    const first = get('s-9');
    expect(first.mentionedEntities).toEqual([mention]);
    expect(first.activePageContext).toBeNull();

    const next = get('s-9');
    expect(next.mentionedEntities).toBeUndefined();
    expect(next.activePageContext).toEqual({ type: 'dashboard' });
  });
});
