/**
 * Checklists resolve from live signals — never from "the user clicked a link".
 *
 * The defect this replaces: the old setup wizard marked EVERY step complete the
 * moment an admin clicked any "Set up …" button. These tests pin the opposite:
 * an item is done only when its signal says so (or, for items with no signal,
 * when the user ticked it), and "all done" waits for every row to resolve.
 */

import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/onboarding.json';
import fr from '@/i18n/locales/fr/onboarding.json';
import { toKeySegment as K } from '@/i18n/keySegment';
import type { TourAudienceContext } from '../../engine/types';
import { CHECKLISTS, resolveChecklist, type ChecklistSignals } from '../checklists';

const tenantAdmin: TourAudienceContext = {
  can: () => true,
  isPlatformAdmin: false,
  isTenantAdmin: true,
};

const empty: ChecklistSignals = {
  connectors: 0,
  integrations: 0,
  users: 1,
  pipelines: 0,
  assets: 0,
  tenants: undefined,
  basicsTourDone: false,
};

const tenantSetup = CHECKLISTS.find((c) => c.id === 'tenant-setup')!;
const platformSetup = CHECKLISTS.find((c) => c.id === 'platform-setup')!;

describe('resolveChecklist', () => {
  it('marks nothing done on a fresh tenant', () => {
    const r = resolveChecklist(tenantSetup, tenantAdmin, empty, undefined);
    expect(r.doneCount).toBe(0);
    expect(r.requiredLeft).toBeGreaterThan(0);
  });

  it('ticks items from live state', () => {
    const r = resolveChecklist(
      tenantSetup,
      tenantAdmin,
      { ...empty, connectors: 1, users: 2, pipelines: 3, assets: 1 },
      undefined
    );
    const done = Object.fromEntries(r.items.map((i) => [i.id, i.isDone]));
    expect(done).toMatchObject({ storage: true, team: true, pipeline: true, 'first-asset': true });
    expect(done.integrations).toBe(false);
  });

  it('counts the admin alone as "no team yet"', () => {
    const r = resolveChecklist(tenantSetup, tenantAdmin, { ...empty, users: 1 }, undefined);
    expect(r.items.find((i) => i.id === 'team')?.isDone).toBe(false);
  });

  it('reports a still-loading signal as unknown, not done', () => {
    const r = resolveChecklist(
      tenantSetup,
      tenantAdmin,
      { ...empty, connectors: undefined },
      undefined
    );
    expect(r.items.find((i) => i.id === 'storage')?.isDone).toBeUndefined();
  });

  it('uses manual ticks only for items without a live signal', () => {
    const r = resolveChecklist(tenantSetup, tenantAdmin, empty, { branding: true, storage: true });
    expect(r.items.find((i) => i.id === 'branding')?.isDone).toBe(true);
    // A manual tick cannot override a live signal.
    expect(r.items.find((i) => i.id === 'storage')?.isDone).toBe(false);
    expect(r.items.find((i) => i.id === 'branding')?.isManual).toBe(true);
    expect(r.items.find((i) => i.id === 'storage')?.isManual).toBe(false);
  });

  it('does not let recommended items hold up "all required done"', () => {
    const r = resolveChecklist(
      tenantSetup,
      tenantAdmin,
      { ...empty, connectors: 1, users: 2, pipelines: 1, assets: 1 },
      undefined
    );
    expect(r.requiredLeft).toBe(0);
    expect(r.doneCount).toBeLessThan(r.total);
  });

  it('hides items the viewer could not act on', () => {
    const limited: TourAudienceContext = {
      ...tenantAdmin,
      can: (action, subject) => !(action === 'list' && subject === 'Connector'),
    };
    const r = resolveChecklist(tenantSetup, limited, empty, undefined);
    expect(r.items.some((i) => i.id === 'storage')).toBe(false);
  });

  it('platform setup: a second tenant ticks "create a tenant"', () => {
    const admin = { ...tenantAdmin, isPlatformAdmin: true };
    const one = resolveChecklist(platformSetup, admin, { ...empty, tenants: 1 }, undefined);
    const two = resolveChecklist(platformSetup, admin, { ...empty, tenants: 2 }, undefined);
    expect(one.items.find((i) => i.id === 'tenants')?.isDone).toBe(false);
    expect(two.items.find((i) => i.id === 'tenants')?.isDone).toBe(true);
  });
});

describe('checklist audiences', () => {
  it('shows platform setup to platform admins only, tenant setup to tenant admins only', () => {
    expect(platformSetup.audience({ ...tenantAdmin, isPlatformAdmin: false })).toBe(false);
    expect(platformSetup.audience({ ...tenantAdmin, isPlatformAdmin: true })).toBe(true);
    expect(tenantSetup.audience({ ...tenantAdmin, isTenantAdmin: false })).toBe(false);
  });
});

describe('checklist copy', () => {
  type ListCopy = Record<
    string,
    { TITLE: string; DESC: string; ITEMS: Record<string, { TITLE: string; DESC: string }> }
  >;
  it.each([
    ['en', en],
    ['fr', fr],
  ])('%s has a title and description for every list and item', (_lang, locale) => {
    const lists = (locale as unknown as { CHECKLISTS: ListCopy }).CHECKLISTS;
    for (const list of CHECKLISTS) {
      expect(lists[K(list.id)]?.TITLE).toBeTruthy();
      expect(lists[K(list.id)]?.DESC).toBeTruthy();
      for (const item of list.items) {
        expect(lists[K(list.id)]?.ITEMS?.[K(item.id)]?.TITLE, `${list.id}.${item.id}`).toBeTruthy();
        expect(lists[K(list.id)]?.ITEMS?.[K(item.id)]?.DESC, `${list.id}.${item.id}`).toBeTruthy();
      }
    }
  });
});
