/**
 * PipelineStateBrowser — groups, documents, and a withheld sensitive value.
 */

import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="#run">{children}</a>,
}));

const { listMock, documentMock } = vi.hoisted(() => ({
  listMock: vi.fn(),
  documentMock: vi.fn(),
}));

vi.mock('../../api/pipelineState', () => ({
  usePipelineStateList: (...args: unknown[]) => listMock(...args),
  usePipelineStateDocument: (...args: unknown[]) => documentMock(...args),
}));

import { PipelineStateBrowser } from '../PipelineStateBrowser';

describe('PipelineStateBrowser', () => {
  it('lists groups, then a group by its encoded key, then a withheld value', async () => {
    listMock.mockImplementation((_id: string, query: { gk?: string }) =>
      query.gk
        ? {
            isLoading: false,
            data: {
              stateEnabled: true,
              items: [{ name: 'voice', revision: 2, sensitive: true, sizeBytes: 10 }],
              nextCursor: null,
            },
          }
        : {
            isLoading: false,
            data: {
              stateEnabled: true,
              groups: [{ group: '_', gk: '_', documents: 1, updatedAt: '' }],
              nextCursor: null,
            },
          }
    );
    documentMock.mockImplementation(
      (_id: string, address: { name?: string }) =>
        ({
          isLoading: false,
          data: address.name
            ? { name: 'voice', revision: 2, value: null, redacted: true, truncated: false }
            : undefined,
        }) as const
    );

    render(<PipelineStateBrowser pipelineId="p1" />);
    await userEvent.click(screen.getByText('_'));
    expect(listMock).toHaveBeenLastCalledWith(
      'p1',
      expect.objectContaining({ scope: 'pipeline', gk: '_' })
    );
    await userEvent.click(screen.getByText('voice'));
    expect(screen.getByText('STATE.SENSITIVE_HIDDEN')).toBeInTheDocument();
  });

  it('says when the pipeline keeps no state', () => {
    listMock.mockReturnValue({ isLoading: false, data: { stateEnabled: false, nextCursor: null } });
    documentMock.mockReturnValue({ isLoading: false, data: undefined });
    render(<PipelineStateBrowser pipelineId="p1" />);
    expect(screen.getByText('STATE.NOT_ENABLED')).toBeInTheDocument();
  });
});
