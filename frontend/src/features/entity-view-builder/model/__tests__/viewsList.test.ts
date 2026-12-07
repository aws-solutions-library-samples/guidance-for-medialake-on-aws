/**
 * The management surface's presentation model.
 *
 * These rows are about DECISIONS, not rendering: which chip variant a state earns, which
 * filter a row survives, and which action a row may offer and why not. Asserting them here
 * rather than through a table is what makes them falsifiable — a variant is a claim about
 * state, and a claim about state should not need a DOM to check.
 */

import { describe, expect, it } from 'vitest';
import type { SourceUpdateAvailability, ViewFlag, ViewOverviewItem } from '../../api/overview';
import {
  VIEWS_FILTERS,
  consumersSeeLabelKey,
  consumersSeeTone,
  updateAvailabilityShownInList,
  diffChangeGlyph,
  diffChangeLabelKey,
  diffChangeVariant,
  diffComparandLabelKey,
  diffKindLabelKey,
  filterCounts,
  flagIsCounted,
  flagLabelKey,
  flagVariant,
  matchesFilter,
  readoptReasonLabelKey,
  rowAffordances,
  sourceUpdateAvailabilityChipKey,
  sourceUpdateAvailabilityLabelKey,
  sourceUpdateAvailabilityVariant,
  sourceLabelKey,
  statusLabelKey,
  statusVariant,
  statusVersion,
  summarize,
} from '../viewsList';

function item(overrides: Partial<ViewOverviewItem> = {}): ViewOverviewItem {
  return {
    entityTypeId: 'person',
    displayName: 'Person',
    typePresent: true,
    typeOrigin: 'tenant',
    status: 'published',
    consumersSee: 'this-view',
    version: 2,
    draftNextVersion: null,
    hasDraft: false,
    platformVersion: null,
    versionCount: 2,
    generationProvenance: 'blank',
    sourceTemplate: null,
    sourceVersion: null,
    sourceCurrency: 'unknown',
    flags: [],
    needsAttention: false,
    checkedAt: null,
    fieldSetResolved: true,
    wizardInProgress: false,
    wizardUpdatedAt: null,
    wizardUpdatedBy: null,
    ...overrides,
  };
}

function flag(overrides: Partial<ViewFlag> = {}): ViewFlag {
  return {
    kind: 'stale-bindings',
    severity: 'attention',
    message: 'two bindings no longer resolve',
    ...overrides,
  };
}

const ALL_GRANTS = { canUpdate: true, canPublish: true, canCreate: true, canDelete: true };

describe('status chips', () => {
  it('gives a platform default an INFORMATIONAL variant, not a success one', () => {
    // A platform seed is a working page but it is not the tenant's own decision, so it
    // reads as information rather than as an accomplishment.
    expect(statusVariant('platform-default')).toBe('primary');
    expect(statusVariant('published')).toBe('success');
  });

  it('treats archived and no-view as neutral rather than as faults', () => {
    // Archiving is a designed state, and "no view" is a fact to act on rather than
    // an error. Colouring either as danger would tell an admin to fix what is not broken.
    expect(statusVariant('archived')).toBe('default');
    expect(statusVariant('none')).toBe('default');
  });

  it('derives every label key from the status, with no gaps', () => {
    expect(statusLabelKey('platform-default')).toBe('VIEW_BUILDER.LIST.STATUS.PLATFORM_DEFAULT');
    expect(statusLabelKey('none')).toBe('VIEW_BUILDER.LIST.STATUS.NONE');
  });

  it('shows the version the STATUS is about, not whichever one is present', () => {
    // A published view with a draft shows the published number; the draft is a second chip.
    // Showing the draft's number on the primary chip would headline a document nobody sees.
    const published = item({ version: 6, draftNextVersion: 7, hasDraft: true });
    expect(statusVersion(published)).toBe(6);

    const draftOnly = item({ status: 'draft', version: null, draftNextVersion: 1 });
    expect(statusVersion(draftOnly)).toBe(1);

    const platform = item({ status: 'platform-default', version: null, platformVersion: 3 });
    expect(statusVersion(platform)).toBe(3);
  });

  it('has no version for archived or absent views', () => {
    expect(statusVersion(item({ status: 'archived', version: null }))).toBeNull();
    expect(statusVersion(item({ status: 'none', version: null }))).toBeNull();
  });
});

describe('the resolution column', () => {
  it('treats the generic fallback as neutral, not as a fault', () => {
    // The generic fallback (resolution-ladder rung 3) is a designed state and readers get a working page. Making the one column
    // that is always true the most alarming thing on the row would be exactly backwards.
    expect(consumersSeeTone('generic-fallback')).toBe('default');
    expect(consumersSeeTone('this-view')).toBe('success');
    expect(consumersSeeTone('platform-default')).toBe('primary');
  });

  it('keys its labels off the resolution, not off the status', () => {
    expect(consumersSeeLabelKey('generic-fallback')).toBe(
      'VIEW_BUILDER.LIST.RESOLUTION.GENERIC_FALLBACK'
    );
  });
});

describe('flag chips', () => {
  it('takes its variant from SEVERITY, never from kind', () => {
    // The same `stale-bindings` conclusion is `attention` on a tenant view and `info` on a
    // platform seed, because no tenant admin can edit a platform seed. Mapping from kind
    // would re-decide that and get every platform row wrong.
    expect(flagVariant(flag({ severity: 'attention' }))).toBe('warning');
    expect(flagVariant(flag({ severity: 'info' }))).toBe('default');
  });

  it('gives the same kind different variants when the severity differs', () => {
    const tenant = flag({ kind: 'stale-bindings', severity: 'attention' });
    const platform = flag({ kind: 'stale-bindings', severity: 'info' });
    expect(flagVariant(tenant)).not.toBe(flagVariant(platform));
  });

  it('counts only the kinds a number means something for', () => {
    // A chip reading "1 type removed" would put a number beside an already-singular fact.
    expect(flagIsCounted('stale-bindings')).toBe(true);
    expect(flagIsCounted('workflow-missing')).toBe(true);
    expect(flagIsCounted('type-removed')).toBe(false);
    expect(flagIsCounted('type-deprecated')).toBe(false);
    expect(flagIsCounted('unchecked')).toBe(false);
  });

  it('keys every drift-plane kind', () => {
    expect(flagLabelKey('type-removed')).toBe('VIEW_BUILDER.LIST.FLAG.TYPE_REMOVED');
    expect(flagLabelKey('workflow-missing')).toBe('VIEW_BUILDER.LIST.FLAG.WORKFLOW_MISSING');
  });
});

describe('the source column label', () => {
  it('says PLATFORM SEED for a platform default, not the tenant provenance', () => {
    // Found by deploying: the fold reports the provenance of the TENANT rows, and a
    // platform-default row has none — so its provenance defaults to `blank` and rendering
    // that verbatim printed "Blank · tenant-authored" beside a "Platform default" chip.
    const platform = item({ status: 'platform-default', version: null, platformVersion: 1 });
    expect(sourceLabelKey(platform)).toBe('VIEW_BUILDER.LIST.SOURCE.PLATFORM_SEED');
  });

  it('has no source at all for a type with no view anywhere', () => {
    expect(sourceLabelKey(item({ status: 'none', version: null }))).toBeNull();
  });

  it('reports the lineage the fold found for a tenant view', () => {
    // With a currency ANSWER present: the fold reports provenance from the Templates
    // read, so a row that has provenance to report is a row whose read succeeded. A row
    // whose read failed is covered below, where `blank` must not read as "tenant-authored".
    expect(
      sourceLabelKey(item({ generationProvenance: 'template', sourceCurrency: 'current' }))
    ).toBe('VIEW_BUILDER.LIST.SOURCE.TEMPLATE');
    expect(sourceLabelKey(item({ generationProvenance: 'wizard', sourceCurrency: 'none' }))).toBe(
      'VIEW_BUILDER.LIST.SOURCE.WIZARD'
    );
  });

  it('never contradicts the status chip', () => {
    // The property behind the defect: a row may not claim tenant authorship while its
    // status says no tenant view exists.
    for (const status of ['platform-default', 'none'] as const) {
      const label = sourceLabelKey(item({ status, version: null }));
      expect(label).not.toBe('VIEW_BUILDER.LIST.SOURCE.BLANK');
    }
  });
});

describe('source currency', () => {
  it('gives the failed READ its own key, distinct from every fact about the source', () => {
    // `unknown` used to map onto UNAVAILABLE, because `unknown` was the only value the
    // server could produce. Now that the currency read exists, the two are different
    // answers — "we could not ask" vs "the source no longer resolves" — and a reader who
    // sees the second sentence for the first case would go looking for a withdrawn
    // template that is sitting there fine.
    expect(sourceUpdateAvailabilityLabelKey('unknown')).toBe('VIEW_BUILDER.LIST.CURRENCY.UNKNOWN');
    expect(sourceUpdateAvailabilityLabelKey('unavailable')).toBe(
      'VIEW_BUILDER.LIST.CURRENCY.UNAVAILABLE'
    );
  });

  it('keys every member of the vocabulary', () => {
    expect(sourceUpdateAvailabilityLabelKey('update-available')).toBe(
      'VIEW_BUILDER.LIST.CURRENCY.UPDATE_AVAILABLE'
    );
    expect(sourceUpdateAvailabilityLabelKey('current')).toBe('VIEW_BUILDER.LIST.CURRENCY.CURRENT');
    expect(sourceUpdateAvailabilityLabelKey('deprecated')).toBe(
      'VIEW_BUILDER.LIST.CURRENCY.DEPRECATED'
    );
    expect(sourceUpdateAvailabilityLabelKey('none')).toBe('VIEW_BUILDER.LIST.CURRENCY.NONE');
  });

  it('never paints a failed read or a withdrawn source as a fault', () => {
    // Neither is the tenant's doing and neither is wrong with their view. Danger here would
    // put the loudest colour on the row least likely to need attention.
    expect(sourceUpdateAvailabilityVariant('unknown')).toBe('default');
    expect(sourceUpdateAvailabilityVariant('unavailable')).toBe('default');
    expect(sourceUpdateAvailabilityVariant('none')).toBe('default');
    expect(sourceUpdateAvailabilityVariant('current')).toBe('success');
    expect(sourceUpdateAvailabilityVariant('update-available')).toBe('warning');
    expect(sourceUpdateAvailabilityVariant('deprecated')).toBe('warning');
  });

  it('keeps the two uninformative values out of the LIST', () => {
    // The whole column was absent in 3.7 for this reason. A per-row "unknown" during a
    // Templates outage is a column of noise, and `none` invites a reader to look for a
    // source that does not exist. The panel says both, once, in a sentence.
    expect(updateAvailabilityShownInList('unknown')).toBe(false);
    expect(updateAvailabilityShownInList('none')).toBe(false);
    for (const shown of ['current', 'update-available', 'deprecated', 'unavailable'] as const) {
      expect(updateAvailabilityShownInList(shown)).toBe(true);
    }
  });

  it('degrades an unrecognised member to unknown rather than leaking a key', () => {
    // A server that grows a seventh member would otherwise print
    // `VIEW_BUILDER.LIST.CURRENCY.PARTIALLY_CURRENT` on screen. "We could not read this"
    // is both readable and true of a value this build does not know.
    const future = 'partially-current' as SourceUpdateAvailability;
    expect(sourceUpdateAvailabilityLabelKey(future)).toBe('VIEW_BUILDER.LIST.CURRENCY.UNKNOWN');
    expect(sourceUpdateAvailabilityChipKey(future)).toBe('VIEW_BUILDER.LIST.CURRENCY_CHIP.UNKNOWN');
  });

  it('does not claim tenant-authored provenance when the currency read failed', () => {
    // `blank` renders as "tenant-authored", and the fold answers `blank` whenever
    // Templates gave it nothing — so a template-derived view was described as
    // hand-written in the same row that admitted it could not read the source.
    const failed = item({ sourceCurrency: 'unknown', generationProvenance: 'blank' });
    expect(sourceLabelKey(failed)).toBe('VIEW_BUILDER.LIST.SOURCE.UNKNOWN');
    // A row carrying local lineage evidence still shows it: the passthrough is worth
    // something even when the live read failed.
    expect(
      sourceLabelKey(item({ sourceCurrency: 'unknown', sourceTemplate: 'person-entity-view' }))
    ).toBe('VIEW_BUILDER.LIST.SOURCE.BLANK');
  });
});

describe('the diff vocabulary', () => {
  it('carries the change as a WORD, not only as a glyph', () => {
    // The a11y rule: an option's label is its accessible name, so "+ SECTION"
    // announces as punctuation. The glyph is decoration; the key is the name.
    expect(diffChangeGlyph('added')).toBe('+');
    expect(diffChangeGlyph('removed')).toBe('−');
    expect(diffChangeGlyph('changed')).toBe('~');
    expect(diffChangeLabelKey('added')).toBe('VIEW_BUILDER.LIST.DIFF.CHANGE.ADDED');
    expect(diffKindLabelKey('section')).toBe('VIEW_BUILDER.LIST.DIFF.KIND.SECTION');
  });

  it('warns only on what the update would REMOVE', () => {
    // Additions and changes are the update's content; a removal is the half that costs the
    // tenant something they authored.
    expect(diffChangeVariant('removed')).toBe('warning');
    expect(diffChangeVariant('added')).toBe('default');
    expect(diffChangeVariant('changed')).toBe('default');
  });

  it('names which of the tenant documents was compared', () => {
    // The client cannot derive this from hasDraft: a type with both compares the ACTIVE one.
    expect(diffComparandLabelKey('active')).toBe('VIEW_BUILDER.LIST.DIFF.COMPARAND.ACTIVE');
    expect(diffComparandLabelKey('draft')).toBe('VIEW_BUILDER.LIST.DIFF.COMPARAND.DRAFT');
  });
});

describe('re-adopt refusals', () => {
  it('maps every server reason onto its own explanation key', () => {
    // The server sends exactly one obstacle; a missing key here would render the raw
    // camelCase reason to an admin, which is the failure this table prevents.
    const reasons = [
      ['noLineage', 'NO_LINEAGE'],
      ['alreadyCurrent', 'ALREADY_CURRENT'],
      ['sourceDeprecated', 'SOURCE_DEPRECATED'],
      ['sourceUnavailable', 'SOURCE_UNAVAILABLE'],
      ['currencyUnknown', 'CURRENCY_UNKNOWN'],
      ['draftInProgress', 'DRAFT_IN_PROGRESS'],
      ['unsupportedSourcePlane', 'UNSUPPORTED_SOURCE_PLANE'],
    ] as const;
    for (const [reason, suffix] of reasons) {
      expect(readoptReasonLabelKey(reason)).toBe(`VIEW_BUILDER.LIST.READOPT.REASON.${suffix}`);
    }
  });
});

describe('filters', () => {
  it('matches a DRAFT filter against a draft on top of a published view', () => {
    // An admin filtering for drafts is looking for unfinished work, and the most important
    // unfinished work sits on a live page. Matching only `status === 'draft'` would hide it.
    const publishedWithDraft = item({ status: 'published', hasDraft: true });
    expect(matchesFilter(publishedWithDraft, 'draft')).toBe(true);
    expect(matchesFilter(publishedWithDraft, 'published')).toBe(true);
  });

  it('reads needs-attention off the drift plane rather than re-deriving it', () => {
    // So the chip and the filter cannot disagree.
    const flagged = item({ needsAttention: true, flags: [flag()] });
    expect(matchesFilter(flagged, 'needs-attention')).toBe(true);
    expect(matchesFilter(item({ flags: [flag({ severity: 'info' })] }), 'needs-attention')).toBe(
      false
    );
  });

  it('counts every filter in one pass, and a row can satisfy several', () => {
    const counts = filterCounts([
      item({ status: 'published' }),
      item({ status: 'published', hasDraft: true, needsAttention: true }),
      item({ status: 'draft', hasDraft: true }),
      item({ status: 'archived' }),
      item({ status: 'none' }),
    ]);
    expect(counts.all).toBe(5);
    expect(counts.published).toBe(2);
    expect(counts.draft).toBe(2);
    expect(counts['needs-attention']).toBe(1);
    expect(counts.archived).toBe(1);
  });

  it('has a count for every filter it offers', () => {
    // A chip with no count is a chip the surface cannot label.
    const counts = filterCounts([item()]);
    for (const filter of VIEWS_FILTERS) {
      expect(counts[filter]).toBeTypeOf('number');
    }
  });
});

describe('the header summary', () => {
  it('counts a platform default as a TYPE but not as a tenant view', () => {
    // "5 tenant views" is a claim about what the tenant has decided, and a seed they never
    // touched is not one of their decisions.
    const summary = summarize([
      item({ status: 'published' }),
      item({ status: 'draft' }),
      item({ status: 'archived' }),
      item({ status: 'platform-default' }),
      item({ status: 'none' }),
    ]);
    expect(summary.types).toBe(5);
    expect(summary.tenantViews).toBe(3);
  });

  it('counts attention off the same boolean the chips use', () => {
    expect(summarize([item({ needsAttention: true }), item()]).needsAttention).toBe(1);
  });
});

describe('row affordances', () => {
  it('offers edit on a PLATFORM DEFAULT, because that is how a tenant customizes it', () => {
    // The create entry point and the edit affordance are the same door. Blocking it
    // would leave a tenant unable to override a seed from the surface built to govern them.
    const platform = item({ status: 'platform-default', version: null, platformVersion: 3 });
    expect(rowAffordances(platform, ALL_GRANTS).edit).toBeNull();
  });

  it('refuses archive when there is nothing published, and says which', () => {
    const draft = item({ status: 'draft', version: null, hasDraft: true });
    expect(rowAffordances(draft, ALL_GRANTS).archive).toBe(
      'VIEW_BUILDER.LIST.DISABLED.NOTHING_PUBLISHED'
    );
    expect(rowAffordances(item(), ALL_GRANTS).archive).toBeNull();
  });

  it('explains that a published view is not hard-deletable rather than offering a control', () => {
    // There is no hard-delete route by design, and the mockup states the rule in prose. A
    // published row with no draft therefore explains the rule; it does not offer a button
    // that would have to fail.
    const published = item({ status: 'published', hasDraft: false });
    expect(rowAffordances(published, ALL_GRANTS).discardDraft).toBe(
      'VIEW_BUILDER.LIST.DISABLED.PUBLISHED_NOT_DELETABLE'
    );
  });

  it('offers the draft discard exactly when a draft exists', () => {
    const withDraft = item({ hasDraft: true });
    expect(rowAffordances(withDraft, ALL_GRANTS).discardDraft).toBeNull();
  });

  it('refuses rollback with only one version, because there is nowhere to roll back TO', () => {
    expect(rowAffordances(item({ versionCount: 1 }), ALL_GRANTS).rollback).toBe(
      'VIEW_BUILDER.LIST.DISABLED.NO_HISTORY'
    );
    expect(rowAffordances(item({ versionCount: 2 }), ALL_GRANTS).rollback).toBeNull();
  });

  it('distinguishes NO versions from ONE version when refusing rollback', () => {
    // Collapsing them printed "there is only one published version" directly beneath "no
    // published versions yet" — two sentences about the same row contradicting each other.
    // Observed on a live account.
    expect(rowAffordances(item({ versionCount: 0 }), ALL_GRANTS).rollback).toBe(
      'VIEW_BUILDER.LIST.DISABLED.NOTHING_PUBLISHED'
    );
    expect(rowAffordances(item({ versionCount: 0 }), ALL_GRANTS).rollback).not.toBe(
      rowAffordances(item({ versionCount: 1 }), ALL_GRANTS).rollback
    );
  });

  it('refuses create when a tenant view already exists', () => {
    expect(rowAffordances(item({ status: 'published' }), ALL_GRANTS).create).toBe(
      'VIEW_BUILDER.LIST.DISABLED.ALREADY_EXISTS'
    );
    expect(rowAffordances(item({ status: 'none' }), ALL_GRANTS).create).toBeNull();
    expect(rowAffordances(item({ status: 'platform-default' }), ALL_GRANTS).create).toBeNull();
  });

  it('refuses everything writeable for a type the catalog does not know', () => {
    // An orphaned view row is listed so an admin can see it, but editing or creating
    // against a type that does not exist would fail at the gate anyway.
    const orphan = item({ typePresent: false, displayName: null });
    const affordances = rowAffordances(orphan, ALL_GRANTS);
    expect(affordances.edit).toBe('VIEW_BUILDER.LIST.DISABLED.TYPE_MISSING');
    expect(affordances.create).toBe('VIEW_BUILDER.LIST.DISABLED.TYPE_MISSING');
  });

  it('names the MISSING GRANT rather than the state when the caller cannot write', () => {
    // Two different refusals: "you may not" and "there is nothing to act on" send an admin
    // to different places, and collapsing them would send them to the wrong one.
    const readOnly = { canUpdate: false, canPublish: false, canCreate: false, canDelete: false };
    const affordances = rowAffordances(item(), readOnly);
    expect(affordances.edit).toBe('VIEW_BUILDER.LIST.DISABLED.NO_WRITE');
    expect(affordances.archive).toBe('VIEW_BUILDER.LIST.DISABLED.NO_PUBLISH');
    expect(affordances.rollback).toBe('VIEW_BUILDER.LIST.DISABLED.NO_PUBLISH');
    expect(affordances.create).toBe('VIEW_BUILDER.LIST.DISABLED.NO_WRITE');
  });

  it('never returns an empty-string reason, which would disable a control silently', () => {
    const affordances = rowAffordances(item({ typePresent: false }), {
      canUpdate: false,
      canPublish: false,
      canCreate: false,
      canDelete: false,
    });
    for (const reason of Object.values(affordances)) {
      expect(reason === null || reason.length > 0).toBe(true);
    }
  });
});
