/**
 * The Schema Builder hand-off decision, and the supersede acknowledgment.
 *
 * Pure TypeScript, key-returning, like its siblings. Two decisions live here because both
 * are places a component would improvise differently the second time:
 *
 * 1. **What the offer says** after a type is published. It has three shapes — create, "you
 *    already have a view", and "we could not tell" — and which one is right depends on facts
 *    a create-only principal may not be allowed to read.
 * 2. **Whether publishing needs the supersede acknowledgment.** Narrow on purpose: only a
 *    WIZARD draft going over a LIVE published view. Asking on every publish would train
 *    authors to click through it, which is how an acknowledgment stops meaning anything.
 *
 * ## `undefined` means UNREADABLE, and a 404 does NOT
 *
 * `GET /entity-views/{id}` raises 404 when the type has neither a draft nor an active view —
 * which is exactly a freshly published type, the story's primary path. So the caller MUST map
 * that 404 to an empty record before calling here, or the offer takes the unknown branch and
 * tells a fully-granted author "we could not check whether this type already has a page". It
 * did, and both halves of that sentence were false. `ViewBuilderRoute` had already drawn the
 * 404-vs-failure distinction for the same read; this did not inherit it.
 *
 * What `undefined` is genuinely for: the offer is gated on `entity-views:create`, and reading
 * the view needs `entity-views:read` at the edge — separate capabilities, so an author who may
 * create can be refused the read that would say whether they should. Claiming "no page yet"
 * there would be a fact nobody checked; hiding the offer would withhold an action they are
 * entitled to. So: offer the wizard, say plainly that we could not check, and let the wizard's
 * own resume pre-check — which a create principal CAN read — sort it out.
 */

import type { ViewRecord } from '../api/drafts';

/** What the hand-off offer should present. */
export type HandoffKind = 'create' | 'has-published-view' | 'unknown';

export interface HandoffOffer {
  kind: HandoffKind;
  titleKey: string;
  bodyKey: string;
  /**
   * The actions to render, in order. The FIRST is primary.
   *
   * `edit-existing` leads on a type that already has a view, per the Rule: the likeliest
   * intent after publishing a schema change is to adjust the page that already exists, and
   * making "start a new draft" primary there invites an accidental supersede.
   */
  actions: HandoffAction[];
}

export type HandoffAction = 'create-view' | 'edit-existing' | 'start-new-draft' | 'decline';

/** What the caller knows that the record does not. */
export interface HandoffGrants {
  /** `entity-views:create`. Without it there is no offer at all. */
  canCreate: boolean;
}

/**
 * Whether to offer anything, and what.
 *
 * `record === undefined` means the read has not answered (loading or refused) — see the
 * module note. `null` is impossible from the hook; it is accepted so a caller cannot get the
 * two confused.
 */
export function handoffOffer(
  record: ViewRecord | null | undefined,
  grants: HandoffGrants
): HandoffOffer | null {
  if (!grants.canCreate) return null;

  if (record == null) {
    return {
      kind: 'unknown',
      titleKey: 'VIEW_BUILDER.HANDOFF.UNKNOWN_TITLE',
      bodyKey: 'VIEW_BUILDER.HANDOFF.UNKNOWN_BODY',
      actions: ['create-view', 'decline'],
    };
  }

  if (record.active != null) {
    // A live view AND a draft in progress is the ordinary mid-iteration shape, and
    // `start-new-draft` CANNOT complete there: the wizard's CTA is blocked by `plan.hasDraft`,
    // and the only remedy — discard-and-recreate — is reachable exclusively from the resume
    // dialog, which needs a saved WIZARD progress row this author does not have. So the
    // action is withheld and the reason is stated. An offer is a claim about the write path.
    if (record.draft != null) {
      return {
        kind: 'has-published-view',
        titleKey: 'VIEW_BUILDER.HANDOFF.HAS_VIEW_TITLE',
        bodyKey: 'VIEW_BUILDER.HANDOFF.HAS_VIEW_AND_DRAFT_BODY',
        actions: ['edit-existing', 'decline'],
      };
    }
    return {
      kind: 'has-published-view',
      titleKey: 'VIEW_BUILDER.HANDOFF.HAS_VIEW_TITLE',
      bodyKey: 'VIEW_BUILDER.HANDOFF.HAS_VIEW_BODY',
      actions: ['edit-existing', 'start-new-draft', 'decline'],
    };
  }

  // A DRAFT with no active view is not "already has a view": nothing is published, so the
  // page a reader gets is still the resolved default. Editing it is the useful action and
  // creating a second one is impossible (ENTITYVIEW-004), so the offer sends them to the
  // editor and does not pretend a fresh wizard run is available.
  if (record.draft != null) {
    return {
      kind: 'has-published-view',
      titleKey: 'VIEW_BUILDER.HANDOFF.HAS_DRAFT_TITLE',
      bodyKey: 'VIEW_BUILDER.HANDOFF.HAS_DRAFT_BODY',
      actions: ['edit-existing', 'decline'],
    };
  }

  return {
    kind: 'create',
    titleKey: 'VIEW_BUILDER.HANDOFF.CREATE_TITLE',
    bodyKey: 'VIEW_BUILDER.HANDOFF.CREATE_BODY',
    actions: ['create-view', 'decline'],
  };
}

export function handoffActionLabelKey(action: HandoffAction): string {
  return `VIEW_BUILDER.HANDOFF.ACTION.${action.toUpperCase().replace(/-/g, '_')}`;
}

// The supersede acknowledgment

/** How this draft came to exist, as the wire spells it. */
export type DraftProvenance = 'blank' | 'template' | 'clone' | 'wizard' | 'ai' | string;

export interface SupersedeCheck {
  /** Whether the publish must be acknowledged before it runs. */
  required: boolean;
  /** The version the acknowledgment names, when there is one. */
  supersededVersion: number | null;
}

/**
 * Whether publishing this draft needs the explicit supersede acknowledgment.
 *
 * Required exactly when a WIZARD draft would go over a LIVE published view. The wizard
 * composes a whole page from an archetype — it is not an edit of what is published — so an
 * author who reached the editor through it may not realise what publishing replaces.
 *
 * Deliberately NOT required for every publish-over-a-live-view: an author who opened the
 * editor on the published body and changed a label knows exactly what they are replacing,
 * and a confirm they see on every publish is one they stop reading. That is the whole value
 * of scoping it.
 */
export function supersedeCheck(
  record: ViewRecord | null | undefined,
  provenance: DraftProvenance | null | undefined
): SupersedeCheck {
  const active = record?.active ?? null;
  const version = active?.version ?? null;
  return {
    required: active != null && provenance === 'wizard',
    supersededVersion: typeof version === 'number' ? version : null,
  };
}
