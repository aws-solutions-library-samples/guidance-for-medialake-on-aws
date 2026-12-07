/**
 * The Schema Builder hand-off decision and the supersede check.
 *
 * Two decisions, and both are about NOT over-claiming:
 *
 * * The offer must not say "this type has no page yet" when nobody could read whether it
 *   does — the offer is gated on `entity-views:create` and the read needs
 *   `entity-views:read`, which are separate capabilities. Loading and refused arrive as the
 *   same `undefined`, so the component owns the spinner and this owns the honest sentence.
 * * The supersede acknowledgment must be NARROW. Asking on every publish-over-a-live-view
 *   trains authors to click through it, which is how an acknowledgment stops meaning
 *   anything — so it is scoped to the case where the author plausibly does not know what
 *   they are replacing: a wizard-composed page going over a published one.
 */

import { describe, expect, it } from 'vitest';
import type { ViewDraftDetail, ViewRecord } from '../../api/drafts';
import { handoffActionLabelKey, handoffOffer, supersedeCheck } from '../handoff';

function detail(overrides: Partial<ViewDraftDetail> = {}): ViewDraftDetail {
  return {
    entityTypeId: 'sports_game',
    scope: 'tenant',
    status: 'draft',
    schemaVersion: '1',
    revision: 1,
    definition: { schemaVersion: '1', entityTypeId: 'sports_game', scope: 'tenant', sections: [] },
    ...overrides,
  } as ViewDraftDetail;
}

const GRANTED = { canCreate: true };

describe('the hand-off offer', () => {
  it('is withheld entirely without the create grant', () => {
    // The entry respects `entity-views:create`. Not "offered and refused" — an author
    // who cannot create a view is not asked whether they would like to.
    expect(handoffOffer({}, { canCreate: false })).toBeNull();
    expect(handoffOffer({ active: detail() }, { canCreate: false })).toBeNull();
  });

  it('offers the wizard for a type with no view at all', () => {
    const offer = handoffOffer({}, GRANTED);
    expect(offer?.kind).toBe('create');
    expect(offer?.actions).toEqual(['create-view', 'decline']);
    expect(offer?.titleKey).toBe('VIEW_BUILDER.HANDOFF.CREATE_TITLE');
  });

  it('leads with edit-existing when the type already has a published view', () => {
    // The AC's ordering, and it is not cosmetic: the first action is primary, and publishing a
    // fresh wizard draft over a live page is the destructive choice.
    const offer = handoffOffer({ active: detail({ status: 'active', version: 2 }) }, GRANTED);
    expect(offer?.kind).toBe('has-published-view');
    expect(offer?.actions).toEqual(['edit-existing', 'start-new-draft', 'decline']);
    expect(offer?.bodyKey).toBe('VIEW_BUILDER.HANDOFF.HAS_VIEW_BODY');
  });

  it('withholds start-new-draft when a live view ALSO has a draft on it', () => {
    /*
      The ordinary mid-iteration shape, and `start-new-draft` cannot complete there: the
      wizard's CTA is blocked by `plan.hasDraft`, and the only remedy — discard-and-recreate —
      is reachable exclusively from the resume dialog, which needs a saved WIZARD progress row
      this author does not have. An offer is a claim about the write path.
    */
    const offer = handoffOffer(
      { active: detail({ status: 'active', version: 2 }), draft: detail() },
      GRANTED
    );
    expect(offer?.actions).toEqual(['edit-existing', 'decline']);
    expect(offer?.bodyKey).toBe('VIEW_BUILDER.HANDOFF.HAS_VIEW_AND_DRAFT_BODY');
  });

  it('sends an unpublished draft to the editor and does NOT offer a second wizard run', () => {
    // A draft with no active view is not "already has a page" — readers still get the
    // resolved default — and a fresh create would collide (ENTITYVIEW-004), so offering one
    // would be an action the write path refuses.
    const offer = handoffOffer({ draft: detail() }, GRANTED);
    expect(offer?.actions).toEqual(['edit-existing', 'decline']);
    expect(offer?.titleKey).toBe('VIEW_BUILDER.HANDOFF.HAS_DRAFT_TITLE');
  });

  it('says plainly that it could not check, rather than claiming there is no page', () => {
    // `undefined` covers a REFUSED read as well as a pending one. Claiming "no page yet"
    // would be a fact nobody checked; hiding the offer would withhold an action the author
    // is entitled to.
    for (const record of [undefined, null] as const) {
      const offer = handoffOffer(record, GRANTED);
      expect(offer?.kind).toBe('unknown');
      expect(offer?.bodyKey).toBe('VIEW_BUILDER.HANDOFF.UNKNOWN_BODY');
      expect(offer?.actions).toEqual(['create-view', 'decline']);
    }
  });

  it('always offers a way out', () => {
    // A modal on a success path with no decline is a trap.
    for (const record of [undefined, {}, { draft: detail() }, { active: detail() }]) {
      expect(handoffOffer(record as ViewRecord, GRANTED)?.actions).toContain('decline');
    }
  });

  it.each([
    ['create-view', 'VIEW_BUILDER.HANDOFF.ACTION.CREATE_VIEW'],
    ['edit-existing', 'VIEW_BUILDER.HANDOFF.ACTION.EDIT_EXISTING'],
    ['start-new-draft', 'VIEW_BUILDER.HANDOFF.ACTION.START_NEW_DRAFT'],
    ['decline', 'VIEW_BUILDER.HANDOFF.ACTION.DECLINE'],
  ] as const)('maps %s to a key', (action, expected) => {
    expect(handoffActionLabelKey(action)).toBe(expected);
  });
});

describe('the supersede acknowledgment', () => {
  it('is required for a WIZARD draft over a live published view', () => {
    const check = supersedeCheck(
      { active: detail({ status: 'active', version: 3 }), draft: detail() },
      'wizard'
    );
    expect(check.required).toBe(true);
    expect(check.supersededVersion).toBe(3);
  });

  it('is NOT required for a hand-authored draft over a live view', () => {
    // An author who opened the editor on the published body and changed a label knows what
    // they are replacing. A confirm on every publish is one nobody reads.
    for (const provenance of ['blank', 'template', 'clone', undefined, null] as const) {
      expect(
        supersedeCheck({ active: detail({ status: 'active', version: 3 }) }, provenance).required
      ).toBe(false);
    }
  });

  it('is NOT required when there is nothing live to replace', () => {
    expect(supersedeCheck({ draft: detail() }, 'wizard').required).toBe(false);
    expect(supersedeCheck({}, 'wizard').required).toBe(false);
    expect(supersedeCheck(undefined, 'wizard').required).toBe(false);
  });

  it('reports no version when the live row carries none', () => {
    // A hand-seeded or installer ACTIVE row can lack a numeric version, and the copy
    // interpolates it — inventing a number there would name a version that does not exist.
    const check = supersedeCheck({ active: detail({ status: 'active' }) }, 'wizard');
    expect(check.required).toBe(true);
    expect(check.supersededVersion).toBeNull();
  });
});
