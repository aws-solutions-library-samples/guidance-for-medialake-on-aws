/**
 * `origin` survives the mapper — the layer a pipeline-minted entity used to die at.
 *
 * `toEntity` narrowed `origin` with a hand-rolled comparison that admitted only `manual`
 * and `workflow`, so `system` — what the Entity Service stores for a record a pipeline
 * minted — became `undefined` before any renderer saw it. The header's origin chip was
 * therefore absent for every such entity, and no component test could catch it: they all
 * construct `Entity` objects directly and never go through the mapper.
 *
 * So this suite asserts the READ, through the hook, which is the only place the bug lived.
 * `HeaderBadges` covers what happens to a value that gets this far.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

import { useEntity } from '../index';
import { ENTITY_ORIGINS } from '../../types';

const ENTITY_ID = 'ent-origin';

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function answerWith(origin: unknown) {
  mockGet.mockImplementation((url: string) => {
    if (url === `entities/${ENTITY_ID}`) {
      return Promise.resolve({
        data: {
          entityId: ENTITY_ID,
          entityTypeId: 'person',
          name: 'Example Person',
          status: 'active',
          origin,
          metadata: {},
        },
      });
    }
    return Promise.resolve({ data: {} });
  });
}

async function readOrigin(origin: unknown) {
  answerWith(origin);
  const { result } = renderHook(() => useEntity(ENTITY_ID), { wrapper });
  await waitFor(() => expect(result.current.isSuccess).toBe(true));
  return result.current.data?.origin;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('Entity.origin survives the read', () => {
  it('keeps `system`, which a pipeline-minted entity always carries', async () => {
    expect(await readOrigin('system')).toBe('system');
  });

  it.each(['manual', 'workflow'] as const)('keeps `%s`', async (origin) => {
    expect(await readOrigin(origin)).toBe(origin);
  });

  it('drops a value the frontend cannot label, rather than passing it through', async () => {
    // The service types `origin` as an open string, so this is reachable. `undefined` is
    // what makes `HeaderBadges` render no chip — better than a chip with no label.
    expect(await readOrigin('something-new')).toBeUndefined();
  });

  it('drops an absent origin', async () => {
    expect(await readOrigin(undefined)).toBeUndefined();
  });

  it('accepts every origin the shared list declares', async () => {
    // Pins the mapper to the SAME list the types and the label map use. A value added to
    // `ENTITY_ORIGINS` without teaching the mapper about it fails here — which is the
    // drift that produced the original bug.
    for (const origin of ENTITY_ORIGINS) {
      expect(await readOrigin(origin)).toBe(origin);
    }
  });
});
