/**
 * Identity review screen — pure helpers, no React.
 *
 * A review opens on one of four screens. Three follow the review's `mode` (one asset,
 * two side by side, a batch); the fourth, `identity`, is for an `identity.proposal`
 * item, which asks a question about people and has no asset of its own to play. The
 * screen is derived from the review, so it needs no field on the wire.
 */

import type {
  IdentityProposalDecisionVerb,
  IdentityProposalEvidence,
  IdentityProposalGroup,
  IdentityProposalKind,
  IdentityProposalPayload,
  IdentityProposalSubject,
  Review,
  ReviewMode,
} from '../types/review';
import { PROPOSAL_KINDS, proposalPayload } from './identity-logic';

/** The screen a review opens on. */
export type ReviewScreen = ReviewMode | 'identity';

/** Which screen `review` opens on: `identity` for a proposal, else its `mode`. */
export function reviewScreenOf(review: Review): ReviewScreen {
  return proposalPayload(review) ? 'identity' : review.mode;
}

/** The family a kind belongs to: the part before its dot. */
export function proposalGroupOf(kind: IdentityProposalKind): IdentityProposalGroup {
  return kind.split('.')[0] as IdentityProposalGroup;
}

/**
 * The families of kinds, in the order the kinds declare them. Derived from the kinds, as
 * the Reviews API derives its own list, so a new kind cannot leave the two out of step.
 */
export const PROPOSAL_GROUPS: readonly IdentityProposalGroup[] = [
  ...new Set(PROPOSAL_KINDS.map(proposalGroupOf)),
];

/** The kinds of one family, or every kind when no family is picked. */
export function kindsInGroup(group: IdentityProposalGroup | null): IdentityProposalKind[] {
  return PROPOSAL_KINDS.filter((kind) => group === null || proposalGroupOf(kind) === group);
}

/** `review` namespace key of a family's label. */
export function proposalGroupLabelKey(group: IdentityProposalGroup): string {
  return `IDENTITY_SCREEN.GROUP.${group.toUpperCase()}`;
}

/** The key that picks each decision on the decision bar. */
export const DECISION_KEYS: Record<IdentityProposalDecisionVerb, string> = {
  merge: 'm',
  keep_distinct: 'd',
  dismiss: 'x',
  bind_to: 'b',
  confirm: 'c',
  reject: 'r',
  choose: 'p',
};

/** The key that moves to the next question, and the one that moves back. */
export const NEXT_KEY = 'j';
export const PREVIOUS_KEY = 'k';

/** The decision `key` picks among those the item offers, or null. */
export function decisionForKey(
  key: string,
  allowed: readonly IdentityProposalDecisionVerb[]
): IdentityProposalDecisionVerb | null {
  const pressed = key.toLowerCase();
  return allowed.find((verb) => DECISION_KEYS[verb] === pressed) ?? null;
}

/** What else a decision needs before it can be sent. */
export type DecisionDetail = 'survivor' | 'chosen' | 'target' | null;

/**
 * The extra answer `verb` needs on this item: which person survives a name-variant
 * merge, which listed person is chosen, or which person a cluster is bound to.
 */
export function decisionDetailOf(
  payload: Pick<IdentityProposalPayload, 'proposalKind'>,
  verb: IdentityProposalDecisionVerb
): DecisionDetail {
  if (verb === 'merge' && payload.proposalKind === 'name.variant') return 'survivor';
  if (verb === 'choose') return 'chosen';
  if (verb === 'bind_to') return 'target';
  return null;
}

/** Marks a region that keeps its own keys (the in-place player has shortcuts of its own). */
export const OWN_KEYS_ATTRIBUTE = 'data-own-keys';

/**
 * Widgets that read letter keys themselves: an open list finds an option by its first
 * letter, and a menu or a dialog has keys of its own.
 */
const KEY_OWNING_ROLES = '[role="listbox"], [role="menu"], [role="dialog"], [role="combobox"]';

/**
 * Whether a key press belongs to something that uses the key itself, so the screen's
 * single-letter shortcuts must leave it alone: a field the reviewer is typing in, an open
 * list, menu or dialog, or a region marked with {@link OWN_KEYS_ATTRIBUTE}.
 */
export function keyBelongsElsewhere(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (target.closest(`[${OWN_KEYS_ATTRIBUTE}], ${KEY_OWNING_ROLES}`)) return true;
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName);
}

/**
 * The question to move to once `decidedId` is decided: the one after it, else the one
 * before it, else none. A decided question leaves a pending list, so the reviewer lands
 * on its neighbour instead of back at the top.
 */
export function nextAfterDecision(ids: readonly string[], decidedId: string): string | null {
  const index = ids.indexOf(decidedId);
  if (index === -1) return ids[0] ?? null;
  return ids[index + 1] ?? ids[index - 1] ?? null;
}

/** The id `delta` steps from `currentId`, staying inside the list; null on an empty list. */
export function stepSelection(
  ids: readonly string[],
  currentId: string | null | undefined,
  delta: number
): string | null {
  if (ids.length === 0) return null;
  const index = currentId ? ids.indexOf(currentId) : -1;
  if (index === -1) return ids[0] ?? null;
  return ids[Math.min(Math.max(index + delta, 0), ids.length - 1)] ?? null;
}

/** Whether a side is a person (has a record to read) rather than an unnamed cluster. */
export function isPersonSide(subject: IdentityProposalSubject): boolean {
  return Boolean(subject.entityId);
}

/**
 * The evidence that belongs to a cluster side: the entries from the asset the cluster
 * was found in. Evidence does not name its side, so the asset is the only tie; a side
 * with no source asset gets none.
 */
export function evidenceForSide(
  subject: IdentityProposalSubject,
  evidence: readonly IdentityProposalEvidence[]
): IdentityProposalEvidence[] {
  if (!subject.hourAssetId) return [];
  return evidence.filter((entry) => entry.assetId === subject.hourAssetId);
}

/**
 * The evidence no cluster side shows on its own card: what is left for the strip under
 * the cards, so no entry is drawn twice.
 */
export function sharedEvidence(
  subjects: readonly IdentityProposalSubject[],
  evidence: readonly IdentityProposalEvidence[]
): IdentityProposalEvidence[] {
  const claimed = new Set(
    subjects
      .filter((subject) => !subject.entityId)
      .flatMap((subject) => evidenceForSide(subject, evidence))
  );
  return evidence.filter((entry) => !claimed.has(entry));
}

/** One moment of an asset to play in place. */
export interface PlayableMoment {
  assetId: string;
  /** Where to open, in milliseconds; absent opens at the start. */
  timeMs?: number | null;
}

/** Whether two moments are the same one (the play button's pressed state). */
export function sameMoment(a: PlayableMoment | null, b: PlayableMoment | null): boolean {
  return Boolean(a && b && a.assetId === b.assetId && (a.timeMs ?? null) === (b.timeMs ?? null));
}

/** A side's stable key within its item. */
export function sideKey(subject: IdentityProposalSubject, index: number): string {
  return `${subject.entityId ?? subject.clusterId ?? subject.role}-${index}`;
}

/** Longest value a fact row shows; a longer one is a paragraph, not a fact. */
const MAX_FACT_LENGTH = 80;

/** One short fact about a person: a field name and its value. */
export interface PersonFact {
  key: string;
  label: string;
  value: string;
}

/** `jobTitle` / `job_title` → `Job title`. */
export function humanizeFieldKey(key: string): string {
  const words = key
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_\-.]+/g, ' ')
    .trim()
    .toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function factValue(value: unknown): string | null {
  if (typeof value === 'string') {
    const text = value.trim();
    return text !== '' && text.length <= MAX_FACT_LENGTH ? text : null;
  }
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  if (Array.isArray(value)) {
    const parts = value.filter((part): part is string => typeof part === 'string' && part !== '');
    const text = parts.join(', ');
    return parts.length > 0 && parts.length === value.length && text.length <= MAX_FACT_LENGTH
      ? text
      : null;
  }
  return null;
}

/** One configured card column: its path, label and value (null when the record has none). */
export interface FactColumn {
  id: string;
  label: string;
  value: string | null;
}

/** Columns the person card already shows in its header, so a fact row would repeat them. */
const HEADER_FACT_PATHS: ReadonlySet<string> = new Set([
  'name',
  'aliases',
  'identityKind',
  'verificationState',
]);

/**
 * The facts a person card shows, at most `limit`.
 *
 * The person type's own card columns come first: they are the fields the tenant chose to
 * summarize a person with (the type's `listColumns`), in the tenant's order. Columns the
 * card header already shows and columns with no value on this record are left out. The
 * rest of the space is filled from the record's short metadata values
 * ({@link personFacts}), never repeating a label.
 */
export function cardFacts(
  columns: readonly FactColumn[],
  metadata: Record<string, unknown> | null | undefined,
  limit: number
): PersonFact[] {
  const facts: PersonFact[] = [];
  const seen = new Set<string>();
  for (const column of columns) {
    if (facts.length >= limit) break;
    const value = column.value?.trim();
    if (!value || HEADER_FACT_PATHS.has(column.id) || seen.has(column.label)) continue;
    seen.add(column.label);
    facts.push({ key: column.id, label: column.label, value });
  }
  // Asked for with room to spare: a record value that repeats a column is skipped below.
  for (const fact of personFacts(metadata, limit + columns.length)) {
    if (facts.length >= limit) break;
    if (seen.has(fact.label)) continue;
    seen.add(fact.label);
    facts.push(fact);
  }
  return facts;
}

/** One group of linked records on a person card: a type and the records of that type. */
export interface RelatedGroup {
  type: string;
  items: Array<{ id: string; name: string }>;
}

/** One end of a link as the card needs it. */
export interface RelatedEnd {
  id: string;
  type?: string | null;
  name?: string | null;
  status?: string | null;
}

/**
 * The records a person is linked to, grouped by type in first-seen order, at most
 * `limit` records in all.
 *
 * Assets are left out (the card lists them under Assets), and so is an end with no name
 * or one that is gone: there is nothing to open. A record linked twice is listed once.
 */
export function groupRelated(ends: readonly RelatedEnd[], limit: number): RelatedGroup[] {
  const groups: RelatedGroup[] = [];
  const seen = new Set<string>();
  let count = 0;
  for (const end of ends) {
    if (count >= limit) break;
    const name = end.name?.trim();
    if (end.type === 'asset' || !name || end.status === 'gone' || seen.has(end.id)) continue;
    seen.add(end.id);
    const type = end.type || '';
    let group = groups.find((candidate) => candidate.type === type);
    if (!group) {
      group = { type, items: [] };
      groups.push(group);
    }
    group.items.push({ id: end.id, name });
    count += 1;
  }
  return groups;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/**
 * The short facts in a person's metadata, at most `limit`.
 *
 * Metadata holds loose values at the top level and one object per schema namespace, so
 * this reads the loose values first and then each namespace's fields, both in the
 * record's own order. Only values a reviewer can read at a glance count: short text,
 * numbers and lists of short text. A long text, a deeper object or an empty value is
 * not a fact for this card; the person page shows those. A field name seen once is not
 * repeated.
 */
export function personFacts(
  metadata: Record<string, unknown> | null | undefined,
  limit: number
): PersonFact[] {
  const facts: PersonFact[] = [];
  const seen = new Set<string>();
  const add = (key: string, field: string, raw: unknown) => {
    if (facts.length >= limit || field.startsWith('_')) return;
    const value = factValue(raw);
    const label = humanizeFieldKey(field);
    if (value === null || label === '' || seen.has(label)) return;
    seen.add(label);
    facts.push({ key, label, value });
  };

  const entries = Object.entries(metadata ?? {});
  for (const [key, raw] of entries) {
    if (!isPlainObject(raw)) add(key, key, raw);
  }
  for (const [namespace, raw] of entries) {
    if (!isPlainObject(raw)) continue;
    for (const [field, value] of Object.entries(raw)) add(`${namespace}.${field}`, field, value);
  }
  return facts;
}

// ---------------------------------------------------------------------------
// The review queue on the left
// ---------------------------------------------------------------------------

/** The queue's tabs: my open reviews, the open ones nobody holds, every open one, done. */
export type IdentityQueueTab = 'mine' | 'unassigned' | 'open' | 'done';

export const IDENTITY_QUEUE_TABS: readonly IdentityQueueTab[] = [
  'mine',
  'unassigned',
  'open',
  'done',
];

/** Every open review: a reviewer's claimed ones stay in view beside the waiting ones. */
export const DEFAULT_IDENTITY_QUEUE_TAB: IdentityQueueTab = 'open';

/** What a tab asks the list for (the API's `status` and `assignee`). */
export interface IdentityTabScope {
  status: string | null;
  assignee: 'me' | 'unassigned' | null;
}

const OPEN_STATUSES = 'pending,in_progress';
const DONE_STATUSES = 'approved,rejected,cancelled,timed_out';

export function tabScope(tab: IdentityQueueTab): IdentityTabScope {
  switch (tab) {
    case 'mine':
      return { status: null, assignee: 'me' };
    case 'unassigned':
      return { status: null, assignee: 'unassigned' };
    case 'open':
      return { status: OPEN_STATUSES, assignee: null };
    case 'done':
      return { status: DONE_STATUSES, assignee: null };
  }
}

/** All reviews a tab's counts hold, or null when the server sent none. */
export function countTotal(
  counts: Partial<Record<IdentityProposalGroup, number>> | null | undefined
): number | null {
  if (!counts) return null;
  return PROPOSAL_GROUPS.reduce((sum, group) => sum + (counts[group] ?? 0), 0);
}

const AGE_UNITS = [
  ['day', 86_400],
  ['hour', 3_600],
  ['minute', 60],
] as const;

/** How long a review has waited, in one short unit ("2h", "3d"); '' when unknown. */
export function ageLabel(
  createdAt: string | null | undefined,
  now: number = Date.now(),
  locale?: string
): string {
  const created = Date.parse(createdAt ?? '');
  if (!Number.isFinite(created)) return '';
  const seconds = Math.max(0, (now - created) / 1000);
  const [unit, size] = AGE_UNITS.find(([, s]) => seconds >= s) ?? AGE_UNITS[2];
  const value = Math.max(1, Math.floor(seconds / size));
  return new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'narrow' }).format(
    value
  );
}

/**
 * How a row names its sides. A question's own two sides (`a`, `b`) read as a pair, with
 * any context person after them; a set of candidates (evidence conflicts) reads as a list.
 */
export interface RowSides {
  joiner: 'pair' | 'list';
  main: IdentityProposalSubject[];
  extra: IdentityProposalSubject[];
}

export function rowSides(subjects: readonly IdentityProposalSubject[]): RowSides {
  const a = subjects.find((s) => s.role === 'a');
  const b = subjects.find((s) => s.role === 'b');
  if (!a && !b) return { joiner: 'list', main: [...subjects], extra: [] };
  const main = [a, b].filter((s): s is IdentityProposalSubject => Boolean(s));
  return { joiner: 'pair', main, extra: subjects.filter((s) => s !== a && s !== b) };
}

/** Whether a review is a retry: a decision on it could not be applied. */
export function isRetry(payload: Pick<IdentityProposalPayload, 'applyError'>): boolean {
  return Boolean(payload.applyError) && payload.applyError !== 'proposal_gone';
}

/** The group key of reviews that name no person (voices and faces nobody has named). */
export const UNNAMED_GROUP = '__unnamed';

export interface PersonGroupRow {
  review: Review;
  /**
   * The person a review is filed under first, when this row is a second appearance: a
   * review about two people shows under both, and only the first counts for J / K.
   */
  alsoUnder: IdentityProposalSubject | null;
}

export interface PersonGroup {
  /** The person's entity id, or {@link UNNAMED_GROUP}. */
  key: string;
  /** A side naming the person (the first one carrying a name), or null when unnamed. */
  subject: IdentityProposalSubject | null;
  rows: PersonGroupRow[];
}

/** Each review's people, once each, in the order its sides name them. */
function peopleOf(review: Review): IdentityProposalSubject[] | null {
  const payload = proposalPayload(review);
  if (!payload) return null;
  const persons: IdentityProposalSubject[] = [];
  for (const subject of payload.subjects) {
    if (subject.entityId && !persons.some((p) => p.entityId === subject.entityId)) {
      persons.push(subject);
    }
  }
  return persons;
}

/**
 * The loaded reviews grouped by the people they name: the busiest person first (ties keep
 * the list's order), the reviews about nobody named last. A review naming two people is
 * filed under the one with more reviews (the first named on a tie) and shown again,
 * marked, under the other, so a person's group is never only a list of greyed rows while
 * they have reviews of their own.
 */
export function groupByPerson(items: readonly Review[]): PersonGroup[] {
  const reviewsOf = new Map<string, number>();
  for (const review of items) {
    for (const person of peopleOf(review) ?? []) {
      const id = person.entityId as string;
      reviewsOf.set(id, (reviewsOf.get(id) ?? 0) + 1);
    }
  }
  const groups = new Map<string, PersonGroup & { first: number }>();
  const add = (key: string, subject: IdentityProposalSubject | null, row: PersonGroupRow) => {
    let group = groups.get(key);
    if (!group) {
      group = { key, subject, rows: [], first: groups.size };
      groups.set(key, group);
    }
    if (!group.subject?.name && subject?.name) group.subject = subject;
    group.rows.push(row);
  };
  for (const review of items) {
    const persons = peopleOf(review);
    if (!persons) continue;
    if (persons.length === 0) {
      add(UNNAMED_GROUP, null, { review, alsoUnder: null });
      continue;
    }
    // Filed under the busiest of its people; a tie keeps the first named.
    const home = persons.reduce((best, person) =>
      (reviewsOf.get(person.entityId as string) ?? 0) >
      (reviewsOf.get(best.entityId as string) ?? 0)
        ? person
        : best
    );
    // The home group first, so a review's own row precedes its marked copies.
    for (const subject of [home, ...persons.filter((p) => p !== home)]) {
      add(subject.entityId as string, subject, {
        review,
        alsoUnder: subject === home ? null : home,
      });
    }
  }
  return [...groups.values()]
    .sort((x, y) => {
      if (x.key === UNNAMED_GROUP) return 1;
      if (y.key === UNNAMED_GROUP) return -1;
      return y.rows.length - x.rows.length || x.first - y.first;
    })
    .map(({ key, subject, rows }) => ({ key, subject, rows }));
}

/** The order J / K walk in a grouped queue: each review once, where it is filed first. */
export function groupedOrder(groups: readonly PersonGroup[]): string[] {
  return groups.flatMap((group) =>
    group.rows.filter((row) => row.alsoUnder === null).map((row) => row.review.reviewId)
  );
}
