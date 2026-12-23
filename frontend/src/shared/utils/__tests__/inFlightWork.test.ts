/**
 * inFlightWork — the mechanism that lets a tenant switch finish tenant-bound
 * work (uploads) before the JWT is refreshed out from under it.
 */

import { describe, expect, it, vi } from 'vitest';
import {
  drainInFlightWork,
  hasInFlightWork,
  beginTenantChange,
  noteSessionTenant,
  registerInFlightWork,
  tenantChangeState,
} from '../inFlightWork';

describe('inFlightWork', () => {
  it('resolves immediately when nothing is registered', async () => {
    await expect(drainInFlightWork()).resolves.toBe(true);
    expect(hasInFlightWork()).toBe(false);
  });

  it('waits for a registered drain to settle before resolving', async () => {
    let released = false;
    const unregister = registerInFlightWork(
      () =>
        new Promise<void>((resolve) => {
          setTimeout(() => {
            released = true;
            resolve();
          }, 20);
        })
    );

    expect(hasInFlightWork()).toBe(true);
    await expect(drainInFlightWork(1000)).resolves.toBe(true);
    expect(released).toBe(true);
    unregister();
  });

  it('reports false on timeout instead of blocking forever', async () => {
    // A stuck upload must never trap the user in a workspace.
    const unregister = registerInFlightWork(() => new Promise<void>(() => {}));
    await expect(drainInFlightWork(30)).resolves.toBe(false);
    unregister();
  });

  it('does not reject when a drain throws', async () => {
    // A failing drain must not break the caller's flow (the tenant switch).
    const unregister = registerInFlightWork(() => Promise.reject(new Error('boom')));
    await expect(drainInFlightWork(1000)).resolves.toBe(true);
    unregister();
  });

  it('unregistering removes the work', () => {
    const unregister = registerInFlightWork(() => Promise.resolve());
    expect(hasInFlightWork()).toBe(true);
    unregister();
    expect(hasInFlightWork()).toBe(false);
  });

  it('waits for every registrant', async () => {
    const order: string[] = [];
    const mk = (name: string, ms: number) =>
      registerInFlightWork(
        () =>
          new Promise<void>((resolve) => {
            setTimeout(() => {
              order.push(name);
              resolve();
            }, ms);
          })
      );
    const u1 = mk('slow', 30);
    const u2 = mk('fast', 5);
    await expect(drainInFlightWork(1000)).resolves.toBe(true);
    expect(order).toEqual(['fast', 'slow']);
    u1();
    u2();
  });

  it('clears its timeout so a resolved drain leaves no pending timer', async () => {
    vi.useFakeTimers();
    try {
      const unregister = registerInFlightWork(() => Promise.resolve());
      const promise = drainInFlightWork(30_000);
      await vi.advanceTimersByTimeAsync(0);
      await expect(promise).resolves.toBe(true);
      expect(vi.getTimerCount()).toBe(0);
      unregister();
    } finally {
      vi.useRealTimers();
    }
  });

  it('a tenant change runs from begin to end; only a new tenant in the session counts', () => {
    const start = tenantChangeState().completed;
    expect(tenantChangeState().running).toBe(false);
    const failed = beginTenantChange('A');
    expect(tenantChangeState().running).toBe(true);
    noteSessionTenant('A'); // a refresh that kept the tenant
    noteSessionTenant(undefined); // signed out
    failed();
    expect(tenantChangeState()).toEqual({ completed: start, running: false });
    const ok = beginTenantChange('A');
    noteSessionTenant('B');
    // Counted at once, before the switch ends: a view mounted now reads the new count.
    expect(tenantChangeState()).toEqual({ completed: start + 1, running: true });
    noteSessionTenant('B');
    ok();
    ok();
    expect(tenantChangeState()).toEqual({ completed: start + 1, running: false });
    noteSessionTenant('C'); // no switch runs: not this mechanism's change
    expect(tenantChangeState().completed).toBe(start + 1);
  });

  it('overlapping changes each end their own mark, and one new tenant counts once', () => {
    const start = tenantChangeState().completed;
    const first = beginTenantChange('B');
    const second = beginTenantChange('B');
    noteSessionTenant('C');
    noteSessionTenant('C');
    first();
    expect(tenantChangeState()).toEqual({ completed: start + 1, running: true });
    noteSessionTenant('D');
    second();
    expect(tenantChangeState()).toEqual({ completed: start + 2, running: false });
  });

  it('a drain alone is not a tenant change', async () => {
    const before = tenantChangeState();
    await drainInFlightWork();
    expect(tenantChangeState()).toEqual(before);
  });
});
