/**
 * Tests for the identity review screen's pure helpers: which screen a review opens on,
 * the decision keys, moving between questions, and the facts a person card shows.
 */

import { describe, expect, it } from 'vitest';
import type { IdentityProposalPayload, Review } from '../types/review';
import { PROPOSAL_KINDS } from './identity-logic';
import {
  DECISION_KEYS,
  OWN_KEYS_ATTRIBUTE,
  PROPOSAL_GROUPS,
  cardFacts,
  decisionDetailOf,
  decisionForKey,
  evidenceForSide,
  groupRelated,
  humanizeFieldKey,
  keyBelongsElsewhere,
  kindsInGroup,
  nextAfterDecision,
  personFacts,
  proposalGroupOf,
  reviewScreenOf,
  sameMoment,
  sharedEvidence,
  stepSelection,
  IDENTITY_QUEUE_TABS,
  UNNAMED_GROUP,
  ageLabel,
  countTotal,
  groupByPerson,
  groupedOrder,
  isRetry,
  rowSides,
  tabScope,
} from './identity-screen';

const proposal: IdentityProposalPayload = {
  proposalId: 'vp_1',
  proposalKind: 'voice.same_voice',
  subjects: [],
  evidence: [],
  allowedDecisions: ['merge', 'keep_distinct', 'dismiss'],
};

function review(partial: Partial<Review>): Review {
  return { reviewId: 'r-1', mode: 'single', ...partial } as Review;
}

describe('reviewScreenOf', () => {
  it('opens an identity proposal on the identity screen', () => {
    expect(
      reviewScreenOf(review({ purpose: 'identity.proposal', identityProposal: proposal }))
    ).toBe('identity');
  });

  it('opens every other review on the screen its mode names', () => {
    expect(reviewScreenOf(review({ mode: 'single' }))).toBe('single');
    expect(reviewScreenOf(review({ mode: 'batch', purpose: 'generic' }))).toBe('batch');
    // Naming and merge reviews play an asset, so they keep the asset workspace.
    expect(reviewScreenOf(review({ mode: 'single', purpose: 'identity.naming' }))).toBe('single');
    expect(reviewScreenOf(review({ mode: 'comparison', purpose: 'identity.merge' }))).toBe(
      'comparison'
    );
  });

  it('does not trust a proposal purpose that carries no payload', () => {
    expect(reviewScreenOf(review({ purpose: 'identity.proposal', identityProposal: null }))).toBe(
      'single'
    );
  });
});

describe('decision keys', () => {
  it('gives every decision its own key, none of them a navigation key', () => {
    const keys = Object.values(DECISION_KEYS);
    expect(new Set(keys).size).toBe(keys.length);
    expect(keys).not.toContain('j');
    expect(keys).not.toContain('k');
  });

  it('picks a decision only when the item offers it', () => {
    expect(decisionForKey('m', ['merge', 'dismiss'])).toBe('merge');
    expect(decisionForKey('M', ['merge', 'dismiss'])).toBe('merge');
    expect(decisionForKey('d', ['merge', 'dismiss'])).toBeNull();
    expect(decisionForKey('q', ['merge', 'dismiss'])).toBeNull();
  });

  it('asks for one more answer only where the server needs it', () => {
    expect(decisionDetailOf({ proposalKind: 'voice.same_voice' }, 'merge')).toBeNull();
    expect(decisionDetailOf({ proposalKind: 'name.variant' }, 'merge')).toBe('survivor');
    expect(decisionDetailOf({ proposalKind: 'face.bind_conflict' }, 'choose')).toBe('chosen');
    expect(decisionDetailOf({ proposalKind: 'face.match' }, 'bind_to')).toBe('target');
    expect(decisionDetailOf({ proposalKind: 'face.match' }, 'dismiss')).toBeNull();
  });
});

describe('keyBelongsElsewhere', () => {
  it('is true for fields and false for everything else', () => {
    expect(keyBelongsElsewhere(document.createElement('input'))).toBe(true);
    expect(keyBelongsElsewhere(document.createElement('textarea'))).toBe(true);
    expect(keyBelongsElsewhere(document.createElement('select'))).toBe(true);
    expect(keyBelongsElsewhere(document.createElement('button'))).toBe(false);
    expect(keyBelongsElsewhere(document.body)).toBe(false);
    expect(keyBelongsElsewhere(null)).toBe(false);
  });

  it.each(['listbox', 'menu', 'dialog', 'combobox'])(
    'is true inside an open %s, which reads letter keys itself',
    (role) => {
      const widget = document.createElement('div');
      widget.setAttribute('role', role);
      const option = document.createElement('div');
      widget.appendChild(option);
      expect(keyBelongsElsewhere(option)).toBe(true);
      expect(keyBelongsElsewhere(widget)).toBe(true);
    }
  );
});

describe('moving between questions', () => {
  const ids = ['a', 'b', 'c'];

  it('steps inside the list and stops at its ends', () => {
    expect(stepSelection(ids, 'a', 1)).toBe('b');
    expect(stepSelection(ids, 'b', -1)).toBe('a');
    expect(stepSelection(ids, 'a', -1)).toBe('a');
    expect(stepSelection(ids, 'c', 1)).toBe('c');
  });

  it('starts at the first question when the current one is not listed', () => {
    expect(stepSelection(ids, 'zz', 1)).toBe('a');
    expect(stepSelection(ids, null, -1)).toBe('a');
    expect(stepSelection([], 'a', 1)).toBeNull();
  });

  it('lands on the neighbour of a decided question', () => {
    expect(nextAfterDecision(ids, 'a')).toBe('b');
    expect(nextAfterDecision(ids, 'c')).toBe('b');
    expect(nextAfterDecision(['a'], 'a')).toBeNull();
    // A question opened from a link and not in the list: go to the top of the list.
    expect(nextAfterDecision(ids, 'zz')).toBe('a');
    expect(nextAfterDecision([], 'zz')).toBeNull();
  });
});

describe('families of kinds', () => {
  it('puts every kind in exactly one family', () => {
    const grouped = PROPOSAL_GROUPS.flatMap((group) => kindsInGroup(group));
    expect([...grouped].sort()).toEqual([...PROPOSAL_KINDS].sort());
    expect(new Set(grouped).size).toBe(grouped.length);
  });

  it('names a family by the part before the dot', () => {
    expect(proposalGroupOf('voice.same_voice')).toBe('voice');
    expect(proposalGroupOf('face.voice_bind')).toBe('face');
    expect(proposalGroupOf('name.variant')).toBe('name');
    expect(proposalGroupOf('evidence.conflict')).toBe('evidence');
  });

  it('offers every kind when no family is picked', () => {
    expect(kindsInGroup(null)).toEqual([...PROPOSAL_KINDS]);
    expect(kindsInGroup('name')).toEqual(['name.variant']);
  });
});

describe('keys that belong to something else', () => {
  it('leaves keys pressed inside a region with its own keys alone', () => {
    const region = document.createElement('div');
    region.setAttribute(OWN_KEYS_ATTRIBUTE, '');
    const inner = document.createElement('button');
    region.appendChild(inner);
    expect(keyBelongsElsewhere(inner)).toBe(true);
    expect(keyBelongsElsewhere(region)).toBe(true);
  });
});

describe('evidence and sides', () => {
  const evidence = [
    { assetId: 'asset-a', timeMs: 1000 },
    { assetId: 'asset-b', timeMs: 2000 },
    { assetId: 'asset-a', timeMs: 3000 },
    { text: 'no asset' },
  ];
  const cluster = { role: 'cluster', clusterId: 'vs_7', hourAssetId: 'asset-a' };
  const person = { role: 'person', entityId: 'ent-1', hourAssetId: 'asset-b' };

  it('gives a cluster the evidence from the asset it was found in', () => {
    expect(evidenceForSide(cluster, evidence)).toEqual([evidence[0], evidence[2]]);
    expect(evidenceForSide({ role: 'cluster', clusterId: 'vs_8' }, evidence)).toEqual([]);
  });

  it('leaves the rest for the strip under the cards, drawing nothing twice', () => {
    expect(sharedEvidence([person, cluster], evidence)).toEqual([evidence[1], evidence[3]]);
  });

  it('claims nothing for a person side: its card shows the record, not the evidence', () => {
    expect(sharedEvidence([person], evidence)).toEqual(evidence);
  });

  it('knows when two moments are the same one', () => {
    expect(sameMoment({ assetId: 'a', timeMs: 5 }, { assetId: 'a', timeMs: 5 })).toBe(true);
    expect(sameMoment({ assetId: 'a' }, { assetId: 'a', timeMs: null })).toBe(true);
    expect(sameMoment({ assetId: 'a', timeMs: 5 }, { assetId: 'a', timeMs: 6 })).toBe(false);
    expect(sameMoment({ assetId: 'a' }, { assetId: 'b' })).toBe(false);
    expect(sameMoment(null, { assetId: 'a' })).toBe(false);
  });
});

describe('cardFacts', () => {
  const columns = [
    { id: 'name', label: 'Name', value: 'Example Anchor' },
    { id: 'identityKind', label: 'Identity kind', value: 'Person' },
    { id: 'profile.jobTitle', label: 'Job title', value: 'News anchor' },
    { id: 'profile.employer', label: 'Employer', value: null },
    { id: 'profile.desk', label: 'Desk', value: '  ' },
  ];

  it('puts the configured columns first, minus what the header shows and what is empty', () => {
    expect(cardFacts(columns, { nationality: 'Example' }, 5)).toEqual([
      { key: 'profile.jobTitle', label: 'Job title', value: 'News anchor' },
      { key: 'nationality', label: 'Nationality', value: 'Example' },
    ]);
  });

  it('does not repeat a configured field from the record, and stops at the limit', () => {
    const metadata = { profile: { jobTitle: 'Reporter', city: 'Example City', beat: 'Politics' } };
    expect(cardFacts(columns, metadata, 2)).toEqual([
      { key: 'profile.jobTitle', label: 'Job title', value: 'News anchor' },
      { key: 'profile.city', label: 'City', value: 'Example City' },
    ]);
  });

  it('falls back to the record when the type configures no columns', () => {
    expect(cardFacts([], { role: 'Reporter' }, 3)).toEqual([
      { key: 'role', label: 'Role', value: 'Reporter' },
    ]);
  });
});

describe('groupRelated', () => {
  const ends = [
    { id: 'org-1', type: 'organization', name: 'Example News', status: 'active' },
    { id: 'asset-1', type: 'asset', name: 'Evening News', status: 'active' },
    { id: 'per-1', type: 'person', name: 'Example Guest', status: 'active' },
    { id: 'org-1', type: 'organization', name: 'Example News', status: 'active' },
    { id: 'org-2', type: 'organization', name: 'Example Desk', status: 'trashed' },
    { id: 'org-3', type: 'organization', name: 'Gone Org', status: 'gone' },
    { id: 'x-1', type: 'topic', name: '  ', status: 'active' },
    { id: 'u-1', name: 'Untyped', status: 'active' },
  ];

  it('groups by type in first-seen order, without assets, repeats or dead ends', () => {
    expect(groupRelated(ends, 10)).toEqual([
      {
        type: 'organization',
        items: [
          { id: 'org-1', name: 'Example News' },
          { id: 'org-2', name: 'Example Desk' },
        ],
      },
      { type: 'person', items: [{ id: 'per-1', name: 'Example Guest' }] },
      { type: '', items: [{ id: 'u-1', name: 'Untyped' }] },
    ]);
  });

  it('counts records, not groups, against the limit', () => {
    const groups = groupRelated(ends, 2);
    expect(groups.flatMap((group) => group.items)).toHaveLength(2);
  });
});

describe('personFacts', () => {
  it('names fields in plain words', () => {
    expect(humanizeFieldKey('jobTitle')).toBe('Job title');
    expect(humanizeFieldKey('job_title')).toBe('Job title');
    expect(humanizeFieldKey('role')).toBe('Role');
  });

  it('reads loose values first, then each namespace, and stops at the limit', () => {
    const facts = personFacts(
      {
        profile: { jobTitle: 'Reporter', employer: 'Example News' },
        nationality: 'Example',
      },
      2
    );
    expect(facts).toEqual([
      { key: 'nationality', label: 'Nationality', value: 'Example' },
      { key: 'profile.jobTitle', label: 'Job title', value: 'Reporter' },
    ]);
  });

  it('keeps only values that read at a glance', () => {
    const facts = personFacts(
      {
        biography: 'x'.repeat(200),
        empty: '  ',
        born: 1970,
        languages: ['English', 'French'],
        mixed: ['English', 3],
        _internal: 'hidden',
        nested: { deeper: { tooDeep: 'no' }, flag: true },
      },
      10
    );
    expect(facts.map((fact) => [fact.label, fact.value])).toEqual([
      ['Born', '1970'],
      ['Languages', 'English, French'],
    ]);
  });

  it('does not repeat a field name and survives no metadata', () => {
    expect(personFacts({ role: 'Anchor', profile: { role: 'Reporter' } }, 5)).toEqual([
      { key: 'role', label: 'Role', value: 'Anchor' },
    ]);
    expect(personFacts(undefined, 5)).toEqual([]);
    expect(personFacts(null, 5)).toEqual([]);
  });
});

describe('the review queue tabs', () => {
  it('asks the API for each tab', () => {
    expect(IDENTITY_QUEUE_TABS).toEqual(['mine', 'unassigned', 'open', 'done']);
    expect(tabScope('mine')).toEqual({ status: null, assignee: 'me' });
    expect(tabScope('unassigned')).toEqual({ status: null, assignee: 'unassigned' });
    expect(tabScope('open')).toEqual({ status: 'pending,in_progress', assignee: null });
    expect(tabScope('done')).toEqual({
      status: 'approved,rejected,cancelled,timed_out',
      assignee: null,
    });
  });

  it('totals a tab from its family counts', () => {
    expect(countTotal({ voice: 2, face: 3, name: 1, evidence: 0 })).toBe(6);
    expect(countTotal({ voice: 2 })).toBe(2);
    expect(countTotal(null)).toBeNull();
  });
});

describe('ageLabel', () => {
  const now = Date.parse('2026-12-17T12:00:00Z');

  it('uses one short unit', () => {
    expect(ageLabel('2026-12-17T10:00:00Z', now, 'en')).toBe('2h');
    expect(ageLabel('2026-12-14T11:00:00Z', now, 'en')).toBe('3d');
    expect(ageLabel('2026-12-17T11:45:00Z', now, 'en')).toBe('15m');
  });

  it('never says zero, and says nothing for an unknown time', () => {
    expect(ageLabel('2026-12-17T11:59:50Z', now, 'en')).toBe('1m');
    expect(ageLabel(null, now, 'en')).toBe('');
    expect(ageLabel('not a date', now, 'en')).toBe('');
  });
});

describe('rowSides', () => {
  const a = { role: 'a', clusterId: 'vs_1' };
  const b = { role: 'b', entityId: 'p-1', name: 'Ada' };
  const person = { role: 'person', entityId: 'p-2', name: 'Grace' };

  it('reads the two sides as a pair, with the context person after them', () => {
    expect(rowSides([a, b, person])).toEqual({ joiner: 'pair', main: [a, b], extra: [person] });
    expect(rowSides([a, person])).toEqual({ joiner: 'pair', main: [a], extra: [person] });
  });

  it('reads candidates as a list', () => {
    const c1 = { role: 'candidate', entityId: 'p-1' };
    const c2 = { role: 'candidate', entityId: 'p-2' };
    expect(rowSides([c1, c2])).toEqual({ joiner: 'list', main: [c1, c2], extra: [] });
  });
});

describe('isRetry', () => {
  it('is a decision that could not be applied, not a question that is gone', () => {
    expect(isRetry({ applyError: 'ENTITY_MERGED' })).toBe(true);
    expect(isRetry({ applyError: 'proposal_gone' })).toBe(false);
    expect(isRetry({ applyError: null })).toBe(false);
  });
});

describe('groupByPerson', () => {
  const ask = (id: string, subjects: IdentityProposalPayload['subjects']) =>
    review({
      reviewId: id,
      purpose: 'identity.proposal',
      identityProposal: { ...proposal, proposalId: id, subjects },
    });
  const ada = { role: 'a', entityId: 'p-ada', name: 'Ada' };
  const omar = { role: 'b', entityId: 'p-omar', name: 'Omar' };
  const grace = { role: 'b', entityId: 'p-grace' };
  const graceNamed = { role: 'person', entityId: 'p-grace', name: 'Grace' };
  const items = [
    ask('r-1', [ada, omar]),
    ask('r-2', [{ role: 'a', clusterId: 'fc_1' }, grace]),
    ask('r-3', [
      { role: 'a', clusterId: 'vs_1' },
      { role: 'b', clusterId: 'vs_2' },
    ]),
    ask('r-4', [
      { role: 'a', clusterId: 'vs_3' },
      { ...ada, role: 'b' },
    ]),
    ask('r-5', [{ role: 'a', clusterId: 'fc_2' }, graceNamed]),
    review({ reviewId: 'naming', purpose: 'identity.naming' }),
  ];

  it('files reviews under each person they name, busiest first, unnamed last', () => {
    const groups = groupByPerson(items);
    expect(groups.map((g) => g.key)).toEqual(['p-ada', 'p-grace', 'p-omar', UNNAMED_GROUP]);
    expect(groups[0]?.rows.map((row) => row.review.reviewId)).toEqual(['r-1', 'r-4']);
    expect(groups[groups.length - 1]?.rows.map((row) => row.review.reviewId)).toEqual(['r-3']);
  });

  it('marks the second appearance of a review about two people', () => {
    const omarGroup = groupByPerson(items).find((g) => g.key === 'p-omar');
    expect(omarGroup?.rows).toHaveLength(1);
    expect(omarGroup?.rows[0]?.alsoUnder?.entityId).toBe('p-ada');
  });

  it('names a group from any side that carries the name', () => {
    const graceGroup = groupByPerson(items).find((g) => g.key === 'p-grace');
    expect(graceGroup?.subject?.name).toBe('Grace');
  });

  it('files a review under the busier of its two people', () => {
    // Stephanie is named second in all three reviews, and is in more than anyone else.
    const steph = { role: 'b', entityId: 'p-steph', name: 'Stephanie' };
    const busy = [
      ask('s-1', [{ role: 'a', entityId: 'p-fran', name: 'Francine' }, steph]),
      ask('s-2', [{ role: 'a', entityId: 'p-steph-2', name: 'Stephanie' }, steph]),
      ask('s-3', [{ role: 'a', entityId: 'p-steph-3', name: 'Stephanie' }, steph]),
    ];
    const groups = groupByPerson(busy);
    expect(groups[0]?.key).toBe('p-steph');
    expect(groups[0]?.rows.every((row) => row.alsoUnder === null)).toBe(true);
    expect(
      groups.slice(1).every((g) => g.rows.every((row) => row.alsoUnder?.entityId === 'p-steph'))
    ).toBe(true);
    expect(groupedOrder(groups)).toEqual(['s-1', 's-2', 's-3']);
  });

  it('walks each review once, where it is filed first', () => {
    expect(groupedOrder(groupByPerson(items))).toEqual(['r-1', 'r-4', 'r-2', 'r-5', 'r-3']);
  });

  it('skips reviews that are not identity questions', () => {
    expect(groupByPerson([review({ reviewId: 'x', purpose: 'generic' })])).toEqual([]);
  });
});
