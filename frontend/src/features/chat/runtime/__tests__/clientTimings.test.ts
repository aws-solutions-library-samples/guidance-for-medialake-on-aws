/** Client timings are sent once per turn through the api client (Q10 A). */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const postMock = vi.fn().mockResolvedValue({});
vi.mock('@/shared/api', () => ({ api: { post: (...a: unknown[]) => postMock(...a) } }));

import { STALL_MS, createClientTimings } from '../clientTimings';

describe('clientTimings', () => {
  beforeEach(() => {
    postMock.mockClear();
  });

  it('sends first-token time and stalls once', () => {
    let t = 1000;
    const timings = createClientTimings(() => t);
    timings.begin('run-1');
    t = 1450;
    timings.firstToken();
    t += STALL_MS + 1;
    timings.firstToken();
    timings.send();
    timings.send();

    expect(postMock).toHaveBeenCalledTimes(1);
    expect(postMock).toHaveBeenCalledWith('agents/runs/run-1/client-timings', {
      firstTokenMs: 450,
      stallCount: 1,
    });
  });

  it('sends nothing for a turn with no streamed text', () => {
    const timings = createClientTimings(() => 0);
    timings.begin('run-2');
    timings.send();
    expect(postMock).not.toHaveBeenCalled();
  });

  it('never throws when the call fails', async () => {
    postMock.mockRejectedValueOnce(new Error('down'));
    let t = 0;
    const timings = createClientTimings(() => t);
    timings.begin('run-3');
    t = 10;
    timings.firstToken();
    expect(() => timings.send()).not.toThrow();
  });
});
