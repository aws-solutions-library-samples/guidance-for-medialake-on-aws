import { beforeEach, describe, expect, it } from 'vitest';
import {
  clearSnapshot,
  loadSnapshot,
  saveSnapshot,
  type DashboardSnapshot,
} from './dashboardStore';

const scope = { userId: 'user-1', tenantId: 'tenant-1' };
const snapshot: DashboardSnapshot = {
  dashboardId: 'dashboard-1',
  widgets: [{ id: 'widget-1', type: 'favorites', config: { limit: 4 } }],
  layouts: {
    lg: [{ i: 'widget-1', x: 0, y: 0, w: 6, h: 4 }],
    md: [{ i: 'widget-1', x: 0, y: 0, w: 3, h: 4 }],
    sm: [{ i: 'widget-1', x: 0, y: 0, w: 1, h: 4 }],
  },
};

describe('dashboard snapshot persistence', () => {
  beforeEach(() => {
    localStorage.clear();
    clearSnapshot();
  });

  it('round-trips only for the same authenticated user and non-empty tenant', () => {
    saveSnapshot(snapshot, scope);
    expect(loadSnapshot(scope)).toEqual(snapshot);

    expect(loadSnapshot({ ...scope, tenantId: 'tenant-2' })).toBeNull();
    expect(localStorage.getItem('dashboard-snapshot')).toBeNull();
  });

  it.each([
    null,
    [],
    'legacy',
    snapshot,
    { version: 1, scope, snapshot: { ...snapshot, widgets: [{}] } },
    {
      version: 1,
      scope,
      snapshot: {
        ...snapshot,
        widgets: [{ id: 'widget-1', type: 'workflow-status', config: { status: 'running' } }],
      },
    },
    {
      version: 1,
      scope,
      snapshot: {
        ...snapshot,
        layouts: { ...snapshot.layouts, lg: [{ i: 'widget-1', x: -1, y: 0, w: 6, h: 4 }] },
      },
    },
    { version: 1, scope, snapshot: { ...snapshot, layouts: { lg: [], md: [] } } },
  ])('discards malformed or unscoped persisted state', (stored) => {
    localStorage.setItem('dashboard-snapshot', JSON.stringify(stored));

    expect(loadSnapshot(scope)).toBeNull();
    expect(localStorage.getItem('dashboard-snapshot')).toBeNull();
  });

  it('does not save without both identity dimensions or with an invalid snapshot', () => {
    saveSnapshot(snapshot, { userId: 'user-1', tenantId: '' });
    expect(localStorage.getItem('dashboard-snapshot')).toBeNull();

    saveSnapshot({ ...snapshot, dashboardId: '' }, scope);
    expect(localStorage.getItem('dashboard-snapshot')).toBeNull();
  });
});
