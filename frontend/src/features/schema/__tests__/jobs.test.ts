/**
 * The job and unit sets, held equal to the contract.
 *
 * The service documents the sets in `docs/api/schema.yaml` (`FieldUnit`, `FieldJob` and its
 * `x-job-rules`) and the screens mirror them so the block screen offers only legal jobs. This
 * test reads that file, so a change on either side fails it. The reader below handles the
 * narrow shape those three schemas use (flow lists and scalars under fixed keys); the frontend
 * has no YAML dependency and the contract file is not a place to add one.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  FIELD_JOBS,
  FIELD_UNITS,
  JOB_RULES,
  UNIT_TYPES,
  isFieldJob,
  jobFitsBlock,
  jobsFor,
} from '../domain';

// The suite runs from `frontend/`, so the repository root is one level up.
const CONTRACT = readFileSync('../docs/api/schema.yaml', 'utf8');

/** The lines of one schema under `components.schemas`, up to the next sibling schema. */
function schemaLines(name: string): string[] {
  const lines = CONTRACT.split('\n');
  const start = lines.findIndex((line) => line === `    ${name}:`);
  expect(start, `${name} is a schema of the contract`).toBeGreaterThan(-1);
  const end = lines.findIndex((line, index) => index > start && /^ {4}\S/.test(line));
  return lines.slice(start + 1, end === -1 ? undefined : end);
}

/** The items of a flow list `[a, b, c]` that may wrap onto following lines. */
function flowList(lines: string[], from: number): string[] {
  let text = '';
  for (let index = from; index < lines.length; index += 1) {
    text += ` ${lines[index]}`;
    if (text.includes(']')) break;
  }
  const inside = text.slice(text.indexOf('[') + 1, text.indexOf(']'));
  return inside
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

/** `enum: [...]` of a schema. */
function enumOf(name: string): string[] {
  const lines = schemaLines(name);
  const at = lines.findIndex((line) => line.trim().startsWith('enum:'));
  expect(at).toBeGreaterThan(-1);
  const inline = lines[at].slice(lines[at].indexOf('enum:') + 5).trim();
  return flowList(inline ? [inline] : lines, inline ? 0 : at + 1);
}

interface ContractRule {
  scopes: string[];
  segmentPlane: boolean;
  types: string[];
}

/** `x-job-rules` of `FieldJob`: scopes, segmentPlane and types of each job. */
function jobRulesOf(): Record<string, ContractRule> {
  const lines = schemaLines('FieldJob');
  const start = lines.findIndex((line) => line.trim() === 'x-job-rules:');
  expect(start).toBeGreaterThan(-1);
  const rules: Record<string, ContractRule> = {};
  let job = '';
  for (let index = start + 1; index < lines.length; index += 1) {
    const line = lines[index];
    const header = /^ {8}(\w+):\s*$/.exec(line);
    if (header) {
      job = header[1];
      rules[job] = { scopes: [], segmentPlane: false, types: [] };
      continue;
    }
    if (!job) continue;
    const field = /^ {10}(scopes|segmentPlane|types):\s*(.*)$/.exec(line);
    if (!field) continue;
    if (field[1] === 'segmentPlane') rules[job].segmentPlane = field[2].trim() === 'true';
    else rules[job][field[1] as 'scopes' | 'types'] = flowList([field[2]], 0);
  }
  return rules;
}

describe('the field job set', () => {
  it('holds the jobs of the contract, in its order', () => {
    expect([...FIELD_JOBS]).toEqual(enumOf('FieldJob'));
    expect(FIELD_JOBS).toHaveLength(11);
    expect(Object.keys(JOB_RULES).sort()).toEqual([...FIELD_JOBS].sort());
  });

  it('holds the rule of each job: scopes, segment plane and accepted types', () => {
    const contract = jobRulesOf();
    expect(Object.keys(contract).sort()).toEqual([...FIELD_JOBS].sort());
    for (const job of FIELD_JOBS) {
      const rule = JOB_RULES[job];
      expect(
        { scopes: [...rule.scopes], segmentPlane: rule.segment, types: [...rule.types] },
        job
      ).toEqual(contract[job]);
    }
  });

  it('recognises a job and nothing else', () => {
    expect(isFieldJob('title')).toBe(true);
    expect(isFieldJob('bogus')).toBe(false);
    expect(isFieldJob(null)).toBe(false);
  });
});

describe('the field unit set', () => {
  it('holds the units of the contract, in its order', () => {
    expect([...FIELD_UNITS]).toEqual(enumOf('FieldUnit'));
    expect(FIELD_UNITS).toHaveLength(10);
  });

  it('is held by number and integer fields only', () => {
    expect([...UNIT_TYPES]).toEqual(['number', 'integer']);
    expect(schemaLines('FieldUnit').join('\n')).toMatch(/Only a `number` or `integer` field/);
  });
});

describe('which jobs a block and a field can hold', () => {
  it('offers a segment block the segment jobs its field type accepts', () => {
    expect(jobsFor('asset', 'segment', 'string')).toEqual([
      'title',
      'color_key',
      'prose',
      'progress',
      'row_kind',
    ]);
    expect(jobsFor('asset', 'segment', 'number')).toEqual([
      'confidence',
      'color_key',
      'part_number',
    ]);
    expect(jobsFor('asset', 'segment', 'array')).toEqual(['part_ranges']);
  });

  it('offers an entity block the record jobs, and no segment job', () => {
    expect(jobsFor('entity', 'asset', 'string')).toEqual(['title', 'subtitle', 'thumbnail']);
    expect(jobsFor('entity', 'asset', 'geoPoint')).toEqual(['geo']);
    expect(jobsFor('collection', 'asset', 'date')).toEqual(['subtitle']);
  });

  it('lets the scope or the segment plane hold a job, as the service decides it', () => {
    // A segment lane block of entity scope may hold both the record jobs and the segment jobs.
    expect(jobFitsBlock('geo', 'entity', 'segment')).toBe(true);
    expect(jobFitsBlock('confidence', 'entity', 'segment')).toBe(true);
    expect(jobFitsBlock('geo', 'asset', 'segment')).toBe(false);
  });

  it('offers nothing on a scope that uses no job, or for an unread type', () => {
    expect(jobsFor('asset', 'asset', 'string')).toEqual([]);
    expect(jobsFor('relationship', 'asset', 'string')).toEqual([]);
    expect(jobsFor('asset', 'segment', undefined)).toEqual([]);
    expect(jobFitsBlock('confidence', 'entity', 'asset')).toBe(false);
  });
});
