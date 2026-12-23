/**
 * Field jobs and units: the two closed sets that replace display rules keyed by field name.
 *
 * A **job** is the one thing a field of a block is for on a screen (the row title, the
 * confidence chip, the paragraph). A **unit** is what a catalog number field measures. Both are
 * config: the screens read them and no code branches on a field's name.
 *
 * The sets and the rules table mirror the schema service (`FieldJob`, `JOB_RULES`, `FieldUnit`;
 * the spec's design sections 3.2 and 3.5), and a test holds them equal to the documented
 * contract. This file imports nothing so the display model (`metadata-model.ts`) can read the
 * job set without a cycle; `domain.ts` re-exports it for the block screen.
 */

/** Every job a display entry can hold, in the order the block screen lists them. */
export const FIELD_JOBS = [
  'title',
  'subtitle',
  'thumbnail',
  'geo',
  'confidence',
  'color_key',
  'prose',
  'progress',
  'row_kind',
  'part_number',
  'part_ranges',
] as const;

export type FieldJob = (typeof FIELD_JOBS)[number];

/** What a number field measures. `px` and `plain` format alike and differ in meaning. */
export const FIELD_UNITS = [
  'bytes',
  'bps',
  'kbps',
  'Hz',
  'fps',
  'seconds',
  'ms',
  'px',
  'LUFS',
  'plain',
] as const;

export type FieldUnit = (typeof FIELD_UNITS)[number];

/** The catalog types that may hold a unit. */
export const UNIT_TYPES: readonly string[] = ['number', 'integer'];

/** The block scopes a job rule names. */
type RuleScope = 'asset' | 'representation' | 'entity' | 'relationship' | 'collection';

/** Where a job may be held and which catalog field types it accepts. */
export interface JobRule {
  /** Block scopes that may hold the job. */
  scopes: readonly RuleScope[];
  /** Whether a segment plane block may hold it. */
  segment: boolean;
  /** Catalog field types the job accepts. */
  types: readonly string[];
}

const TEXT = ['string', 'text', 'enum'] as const;

/** `presentation.JOB_RULES` on the service. */
export const JOB_RULES: Readonly<Record<FieldJob, JobRule>> = {
  title: { scopes: ['entity', 'collection'], segment: true, types: TEXT },
  subtitle: {
    scopes: ['entity', 'collection'],
    segment: false,
    types: [...TEXT, 'number', 'integer', 'date', 'datetime'],
  },
  thumbnail: { scopes: ['entity', 'collection'], segment: false, types: ['string'] },
  geo: { scopes: ['entity', 'collection'], segment: false, types: ['geoPoint'] },
  confidence: { scopes: [], segment: true, types: ['number'] },
  color_key: { scopes: [], segment: true, types: ['string', 'enum', 'integer', 'number'] },
  prose: { scopes: [], segment: true, types: ['string', 'text'] },
  progress: { scopes: [], segment: true, types: ['string', 'enum'] },
  row_kind: { scopes: [], segment: true, types: ['string', 'enum'] },
  part_number: { scopes: [], segment: true, types: ['integer', 'number'] },
  part_ranges: { scopes: [], segment: true, types: ['array'] },
};

/** True when a job's value is on the list of jobs (the wire may carry anything). */
export function isFieldJob(value: unknown): value is FieldJob {
  return typeof value === 'string' && (FIELD_JOBS as readonly string[]).includes(value);
}

/** True when a block of this scope and plane may hold the job at all. */
export function jobFitsBlock(job: FieldJob, scope: string, plane: string): boolean {
  const rule = JOB_RULES[job];
  // As the service decides it (`_job_allowed_on`): the scope holds it, or the block is a
  // segment lane and the job is a segment job.
  return (
    (rule.scopes as readonly string[]).includes(scope) || (rule.segment && plane === 'segment')
  );
}

/**
 * The jobs a field of `type` can hold on a block of this scope and plane. A field whose type
 * is not known (the version is unread) is offered none: the server refuses a job on a type it
 * does not accept, so the pick lists only what is certain.
 */
export function jobsFor(scope: string, plane: string, type: string | undefined): FieldJob[] {
  if (!type) return [];
  return FIELD_JOBS.filter(
    (job) => jobFitsBlock(job, scope, plane) && JOB_RULES[job].types.includes(type)
  );
}
