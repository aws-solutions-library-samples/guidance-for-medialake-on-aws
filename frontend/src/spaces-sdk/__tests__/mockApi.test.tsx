/**
 * The stories' mock API: several story hosts can be mounted at once (a docs page shows every
 * story of a file), and the real `fetch` has to be back when the last one goes, in any order.
 */
import { render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { installMockApi } from '../stories/mockApi';
import { StoryHost } from '../stories/StoryHost';

const real = globalThis.fetch;
const get = async (path: string) => {
  const r = await globalThis.fetch(`https://api.example.invalid/v1/${path}`);
  return { status: r.status, body: await r.json() };
};

afterEach(() => {
  globalThis.fetch = real;
});

describe('installMockApi with several installs', () => {
  it('answers each install from its own fixtures while the others are installed', async () => {
    const a = installMockApi([{ match: /^GET \/v1\/a$/, data: 'from-a' }]);
    const b = installMockApi([{ match: /^GET \/v1\/b$/, data: 'from-b' }]);
    expect((await get('a')).body.data).toBe('from-a');
    expect((await get('b')).body.data).toBe('from-b');
    expect((await get('nothing')).status).toBe(404);
    a();
    b();
  });

  it('puts the real fetch back after the last one, whatever the order', () => {
    for (const order of [
      [0, 1, 2],
      [2, 1, 0],
      [1, 0, 2],
      [1, 2, 0],
    ]) {
      const undo = [0, 1, 2].map((i) =>
        installMockApi([{ match: new RegExp(`^GET /v1/${i}$`), data: i }])
      );
      expect(globalThis.fetch).not.toBe(real);
      order.forEach((i, n) => {
        undo[i]();
        if (n < 2) expect(globalThis.fetch).not.toBe(real);
      });
      expect(globalThis.fetch).toBe(real);
    }
  });

  it('answers a request after another install was removed first', async () => {
    const a = installMockApi([{ match: /^GET \/v1\/a$/, data: 'from-a' }]);
    const b = installMockApi([{ match: /^GET \/v1\/b$/, data: 'from-b' }]);
    a();
    expect((await get('b')).body.data).toBe('from-b');
    expect((await get('a')).status).toBe(404);
    b();
  });

  it('the newest table answers first when two match the same request', async () => {
    const older = installMockApi([{ match: /^GET \/v1\/same$/, data: 'older' }]);
    const newer = installMockApi([{ match: /^GET \/v1\/same$/, data: 'newer' }]);
    expect((await get('same')).body.data).toBe('newer');
    newer();
    expect((await get('same')).body.data).toBe('older');
    older();
  });

  it('a second uninstall of the same install changes nothing', () => {
    const a = installMockApi([]);
    const b = installMockApi([]);
    a();
    a();
    expect(globalThis.fetch).not.toBe(real);
    b();
    expect(globalThis.fetch).toBe(real);
  });
});

describe('several story hosts mounted at once', () => {
  it('restores the real fetch once all are unmounted, in any order', () => {
    const one = render(<StoryHost>one</StoryHost>);
    const two = render(<StoryHost>two</StoryHost>);
    const three = render(<StoryHost>three</StoryHost>);
    expect(globalThis.fetch).not.toBe(real);
    two.unmount();
    one.unmount();
    expect(globalThis.fetch).not.toBe(real);
    three.unmount();
    expect(globalThis.fetch).toBe(real);
  });
});
