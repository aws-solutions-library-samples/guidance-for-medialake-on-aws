/**
 * Getting-started checklists.
 *
 * Two lists, because setup happens at two levels:
 *  - `platform-setup` — a platform administrator bootstrapping the deployment
 *    (regions, tenants, tenant policy, observability, onboarding policy).
 *  - `tenant-setup` — a tenant administrator making one tenant usable
 *    (storage, credentials, people, a first pipeline, a first asset).
 *
 * Items are "done" from LIVE state wherever the product has a signal (a connector
 * exists, a second user exists, …) so a checklist can never claim work that did
 * not happen — the failure mode of the old wizard, which marked every step done
 * the moment an admin clicked any link. Items with no readable signal (reviewing
 * regions, say) are ticked by hand and the tick is stored per user.
 */

import type { TourAudienceContext } from '../engine/types';

export type ChecklistId = 'platform-setup' | 'tenant-setup';

/** The live signals a checklist can read. Computed once by `useChecklistSignals`. */
export interface ChecklistSignals {
  connectors: number | undefined;
  integrations: number | undefined;
  users: number | undefined;
  pipelines: number | undefined;
  assets: number | undefined;
  tenants: number | undefined;
  /** Personal: the basics tour is completed (current version). */
  basicsTourDone: boolean;
}

export interface ChecklistItemDef {
  /** Stable, persisted id. */
  id: string;
  /** Where "Do it" goes. */
  to: string;
  /** Live completion. Omit for a hand-ticked item. */
  done?: (s: ChecklistSignals) => boolean | undefined;
  /** Shown but does not block "all done". */
  recommended?: boolean;
  /** Hide the item from viewers who could not act on it. */
  audience?: (ctx: TourAudienceContext) => boolean;
  /** A tour that walks through this item. */
  tourId?: string;
  /** Guide chapter for the item. */
  helpChapter?: string;
  /** Special inline action rendered beside the link. */
  extra?: 'sample-data' | 'start-basics';
}

export interface ChecklistDef {
  id: ChecklistId;
  audience: (ctx: TourAudienceContext) => boolean;
  items: ChecklistItemDef[];
}

const gt = (n: number | undefined, min: number) => (n === undefined ? undefined : n > min);

export const CHECKLISTS: ChecklistDef[] = [
  {
    id: 'platform-setup',
    audience: (ctx) => ctx.isPlatformAdmin,
    items: [
      { id: 'regions', to: '/platform/regions', tourId: 'platform' },
      { id: 'tenants', to: '/platform/tenants', done: (s) => gt(s.tenants, 1) },
      { id: 'tenant-config', to: '/platform/tenant-config' },
      { id: 'observability', to: '/platform/observability', recommended: true },
      { id: 'onboarding-policy', to: '/settings/general', recommended: true },
    ],
  },
  {
    id: 'tenant-setup',
    audience: (ctx) => ctx.isTenantAdmin,
    items: [
      {
        id: 'storage',
        to: '/settings/connectors',
        done: (s) => gt(s.connectors, 0),
        audience: ({ can }) => can('list', 'Connector'),
        tourId: 'connectors',
      },
      {
        id: 'integrations',
        to: '/workflows/integrations',
        done: (s) => gt(s.integrations, 0),
        recommended: true,
        audience: ({ can }) => can('read', 'Integration'),
      },
      {
        id: 'team',
        to: '/settings/users',
        done: (s) => gt(s.users, 1),
        audience: ({ can }) => can('read', 'User'),
        tourId: 'access',
      },
      {
        id: 'pipeline',
        to: '/workflows/templates',
        done: (s) => gt(s.pipelines, 0),
        audience: ({ can }) => can('read', 'Workflow'),
        tourId: 'workflows',
        helpChapter: '02-first-pipeline',
      },
      {
        id: 'first-asset',
        to: '/assets',
        done: (s) => gt(s.assets, 0),
        audience: ({ can }) => can('read', 'Asset'),
        extra: 'sample-data',
      },
      { id: 'branding', to: '/settings/appearance', recommended: true },
      {
        id: 'basics-tour',
        to: '/',
        done: (s) => s.basicsTourDone,
        recommended: true,
        extra: 'start-basics',
      },
    ],
  },
];

export interface ChecklistItemState extends ChecklistItemDef {
  /** True/false from live state or a manual tick; undefined while loading. */
  isDone: boolean | undefined;
  /** Ticked by hand (no live signal). */
  isManual: boolean;
}

/** Resolve a checklist's visible items against signals and manual ticks. */
export function resolveChecklist(
  def: ChecklistDef,
  ctx: TourAudienceContext,
  signals: ChecklistSignals,
  manual: Record<string, boolean> | undefined
): { items: ChecklistItemState[]; doneCount: number; requiredLeft: number; total: number } {
  const items = def.items
    .filter((i) => (i.audience ? i.audience(ctx) : true))
    .map((i) => {
      const isManual = !i.done;
      const isDone = i.done ? i.done(signals) : !!manual?.[i.id];
      return { ...i, isDone, isManual };
    });
  const doneCount = items.filter((i) => i.isDone).length;
  const requiredLeft = items.filter((i) => !i.recommended && !i.isDone).length;
  return { items, doneCount, requiredLeft, total: items.length };
}
