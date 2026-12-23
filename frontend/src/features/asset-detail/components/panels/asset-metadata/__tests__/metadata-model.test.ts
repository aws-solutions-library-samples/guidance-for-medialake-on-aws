/**
 * Asset Metadata pure helpers.
 */
import { describe, it, expect } from 'vitest';
import {
  editableValue,
  formatValue,
  namespaceMatches,
  identityMatches,
  provenanceLine,
  addedByLabel,
  versionAttribution,
  shortModelId,
  splitBase,
  BASE_NAMESPACE,
} from '../metadata-model';
import type { MetadataNamespaceEntry } from '../../../../api/metadata';

const entry = (overrides: Partial<MetadataNamespaceEntry> = {}): MetadataNamespaceEntry => ({
  namespace: 'descriptive',
  activeVersion: 3,
  versionCount: 3,
  candidateVersion: null,
  provenance: null,
  updatedAt: '2026-07-10T00:00:00Z',
  complianceStatus: 'unvalidated',
  ...overrides,
});

describe('formatValue', () => {
  it('formats for reading: units, lists, and JSON only as a last resort', () => {
    expect(formatValue('x')).toBe('x');
    expect(formatValue(4)).toBe('4');
    expect(formatValue(null)).toBe('—');
    expect(formatValue({ a: 1 })).toBe('{"a":1}');
    // A list of tags reads as a list. The JSON literal it used to render was the
    // wire shape leaking into the UI.
    expect(formatValue(['t1', 't2'])).toBe('t1, t2');
    // Units come from the field's catalog format, never from its name.
    expect(formatValue(8_000_000, { type: 'number', unit: 'bps' })).toBe('8.0 Mbps');
    expect(formatValue(612_000_000, { type: 'integer', unit: 'bytes' })).toBe('583.65 MB');
    expect(formatValue(8_000_000)).toBe('8,000,000');
    expect(formatValue(1_048_576, { type: 'number', unit: null })).toBe('1,048,576');
  });

  it('keeps the editable text verbatim so display never round-trips into storage', () => {
    // The inline editor seeds its draft from `editableValue`, NOT from
    // `formatValue` — otherwise saving an untouched bitrate field would write the
    // literal "8.0 Mbps" over 8000000.
    expect(editableValue(8_000_000)).toBe('8000000');
    expect(editableValue(['t1', 't2'])).toBe('["t1","t2"]');
    expect(editableValue(null)).toBe('');
  });
});

describe('namespaceMatches — the text the reader sees', () => {
  const values = { weight: 612_000_000, rate: 8_000_000, summary: 'x' };
  const fields = {
    formats: new Map([
      ['weight', { type: 'integer', unit: 'bytes' as const }],
      ['rate', { type: 'number', unit: 'bps' as const }],
    ]),
    labels: new Map([['summary', { displayName: 'Résumé' }]]),
  };

  it('finds a value by the text it is drawn as', () => {
    expect(namespaceMatches('technical', values, '8.0 Mbps', undefined, fields)).toBe(true);
    expect(namespaceMatches('technical', values, '583.65 MB', undefined, fields)).toBe(true);
  });

  it('still finds a value by what is stored', () => {
    expect(namespaceMatches('technical', values, '8000000', undefined, fields)).toBe(true);
    expect(namespaceMatches('technical', values, '612000000', undefined, fields)).toBe(true);
  });

  it('finds an enum value by its catalog name', () => {
    const named = {
      formats: new Map([
        [
          'state',
          { type: 'enum', unit: null, valueNames: { live: { en: 'In progress' } } } as never,
        ],
      ]),
    };
    expect(namespaceMatches('x', { state: 'live' }, 'in progress', undefined, named)).toBe(true);
    expect(namespaceMatches('x', { state: 'live' }, 'live', undefined, named)).toBe(true);
  });

  it('finds a field by the label it is drawn with', () => {
    expect(namespaceMatches('technical', values, 'résumé', undefined, fields)).toBe(true);
  });

  it('does not find the drawn text of a value without the formats, nor a stray word', () => {
    expect(namespaceMatches('technical', values, '8.0 Mbps')).toBe(false);
    expect(namespaceMatches('technical', values, 'gigabit', undefined, fields)).toBe(false);
  });
});

describe('namespaceMatches', () => {
  const values = { shoot_day: 'day-1', summary: 'Aerial coastal tour' };
  it('matches name, keys, and values case-insensitively; empty query passes', () => {
    expect(namespaceMatches('descriptive', values, '')).toBe(true);
    expect(namespaceMatches('descriptive', values, 'DESCRIP')).toBe(true);
    expect(namespaceMatches('descriptive', values, 'shoot_day')).toBe(true);
    expect(namespaceMatches('descriptive', values, 'coastal')).toBe(true);
    expect(namespaceMatches('descriptive', values, 'nomatch-xyz')).toBe(false);
  });
});

describe('identityMatches', () => {
  it('matches title/description/tags', () => {
    const fields = { title: 'Aurora', description: 'Dawn flight', tags: ['drone'] };
    expect(identityMatches('', fields)).toBe(true);
    expect(identityMatches('aurora', fields)).toBe(true);
    expect(identityMatches('drone', fields)).toBe(true);
    expect(identityMatches('zzz', fields)).toBe(false);
  });
});

describe('provenanceLine', () => {
  it('marks model/run authorship with system=true', () => {
    const line = provenanceLine(
      entry({ provenance: { createdByRunId: 'run-71aabbcc', modelId: 'claude-opus-4-8' } })
    );
    expect(line).toMatchObject({ system: true });
    expect(line?.author).toContain('claude-opus-4-8');
    expect(line?.author).toContain('71aabbcc');
  });

  it('names human authors with system=false', () => {
    const line = provenanceLine(entry({ provenance: { createdBy: 'u-jrivera', origin: 'write' } }));
    expect(line).toMatchObject({ system: false, author: 'u-jrivera' });
  });

  it('matches on the governed display name as well as the machine key', () => {
    expect(namespaceMatches('descriptive', {}, 'Descriptive', 'Descriptive')).toBe(true);
    expect(namespaceMatches('descriptive', {}, 'shoot', 'Descriptive')).toBe(false);
  });

  it('returns null with no provenance and no timestamp', () => {
    expect(provenanceLine(entry({ provenance: null, updatedAt: null }))).toBeNull();
  });

  it('prefers the resolved pipeline name over the opaque run reference', () => {
    const line = provenanceLine(
      entry({
        provenance: {
          createdByRunId: 'nr-71aabbcc',
          executionId: 'exec-9',
          modelId: 'claude-opus-4-8',
        },
      }),
      { pipelineName: 'Ingest video' }
    );
    expect(line?.system).toBe(true);
    expect(line?.author).toBe('Ingest video · claude-opus-4-8');
    expect(line?.author).not.toContain('71aabbcc');
  });

  it('treats an execution alone as a system write', () => {
    const line = provenanceLine(entry({ provenance: { executionId: 'exec-9' } }), {
      pipelineName: 'Transcode proxy',
    });
    expect(line).toMatchObject({ system: true, author: 'Transcode proxy' });
  });

  it('uses the localized run fallback when the execution cannot be named', () => {
    const line = provenanceLine(entry({ provenance: { createdByRunId: 'nr-71aabbcc' } }), {
      pipelineName: '   ',
      runFallbackLabel: (ref) => `exécution n° ${ref}`,
    });
    expect(line?.author).toBe('exécution n° 71aabbcc');
  });
});

describe('addedByLabel', () => {
  it('names the user when one created the asset', () => {
    expect(addedByLabel({ createdBy: 'alice', connectorId: 'c-1' }, 'Intake', 'connector')).toBe(
      'alice'
    );
  });

  it('names the connector for a connector-discovered asset', () => {
    // The S3 connector registers with no user — createdBy is the empty string.
    expect(
      addedByLabel({ createdBy: '', connectorId: 'c-1' }, 'Media Lake intake', 'connector')
    ).toBe('Media Lake intake');
  });

  it('falls back to a generic label while the connector name is unresolved', () => {
    expect(addedByLabel({ createdBy: '', connectorId: 'c-1' }, undefined, 'connector')).toBe(
      'connector'
    );
  });

  it('shows a dash only when there is genuinely nothing to say', () => {
    expect(addedByLabel({ createdBy: '', connectorId: null }, undefined, 'connector')).toBe('—');
  });
});

describe('versionAttribution', () => {
  const resolve = (id: string | null | undefined) => (id === 'u-1' ? 'Alice Example' : (id ?? '—'));

  it('names a person through the resolver, never by raw id', () => {
    const a = versionAttribution({ createdBy: 'u-1', createdByType: 'user' }, resolve);
    expect(a).toMatchObject({ kind: 'person', who: 'Alice Example' });
  });

  it('names the pipeline for a workflow write and carries prompt + model', () => {
    const a = versionAttribution(
      {
        createdBy: 'run-9',
        createdByType: 'workflow',
        createdByRunId: 'run-abcdefgh',
        provenance: {
          origin: 'pipeline',
          actor: { kind: 'pipeline', id: 'pipe' },
          derivedFrom: [],
          writtenAt: 't',
          contributions: [
            {
              role: 'r',
              invocationId: 'i',
              assurance: 'asserted',
              promptAlias: 'latest',
              model: { kind: 'model', id: 'mdl', coordinate: 'prov/m', nameAtWrite: 'm' },
              prompt: { kind: 'prompt', id: 'p', version: 2, nameAtWrite: 'Prompt P' },
            },
          ],
        },
      },
      resolve,
      'My Pipeline'
    );
    expect(a.kind).toBe('workflow');
    expect(a.who).toBe('My Pipeline');
    expect(a.prompt).toEqual({ promptId: 'p', version: 2, alias: 'latest', name: 'Prompt P' });
    // The model's name as it was when written.
    expect(a.modelId).toBe('m');
  });

  it('falls back to the run reference when the pipeline name is unknown', () => {
    const a = versionAttribution(
      { createdBy: 'run-9', createdByType: 'workflow', createdByRunId: 'run-abcdefgh' },
      resolve
    );
    expect(a.who).toBe('run #abcdefgh');
  });

  it('infers a workflow from a model id on rows that predate createdByType', () => {
    const a = versionAttribution({ createdBy: 'x', modelId: 'm' }, resolve);
    expect(a.kind).toBe('workflow');
  });

  it('infers a person from a bare createdBy on rows that predate createdByType', () => {
    const a = versionAttribution({ createdBy: 'u-1' }, resolve);
    expect(a).toMatchObject({ kind: 'person', who: 'Alice Example' });
  });

  it('is honest when nothing is recorded', () => {
    expect(versionAttribution({}, resolve)).toMatchObject({ kind: 'unknown', who: '—' });
  });
});

describe('shortModelId', () => {
  it('drops a provider/region namespace', () => {
    expect(shortModelId('anthropic.claude-sonnet-4-5')).toBe('claude-sonnet-4-5');
    expect(shortModelId('us.anthropic.claude-3-5-sonnet-20240620-v1:0')).toBe(
      'claude-3-5-sonnet-20240620-v1:0'
    );
  });

  it('keeps a version dot that is part of the model name', () => {
    // `.pop()` used to render this as "5".
    expect(shortModelId('pegasus1.5')).toBe('pegasus1.5');
    expect(shortModelId('twelvelabs.pegasus-1.5')).toBe('pegasus-1.5');
  });

  it('leaves an un-namespaced id alone', () => {
    expect(shortModelId('gpt-4o')).toBe('gpt-4o');
  });
});

describe('versionAttribution — agent writes', () => {
  const resolve = (id: string | null | undefined) => (id === 'u-1' ? 'Rachel Avery' : (id ?? ''));
  it('names the agent and who it acted for, not the gateway service', () => {
    const a = versionAttribution(
      {
        createdBy: 'agents-runtime',
        createdByType: 'service',
        provenance: {
          origin: 'agent',
          actor: { kind: 'agent', id: 'agent_interface' },
          agentRun: {
            invocationId: 'inv-1',
            agent: { kind: 'agent', id: 'agent_interface', nameAtWrite: 'Media Lake Assistant' },
            principal: { kind: 'user', id: 'u-1' },
          },
          contributions: [],
          derivedFrom: [],
          writtenAt: 't',
        },
      },
      resolve
    );
    expect(a).toMatchObject({
      kind: 'agent',
      who: 'Media Lake Assistant',
      onBehalfOf: 'Rachel Avery',
    });
  });
});

describe('splitBase', () => {
  it('takes description and tags out of the namespace list, because the Identity card shows them', () => {
    const base = entry({ namespace: BASE_NAMESPACE });
    const technical = entry({ namespace: 'technical.video' });
    const custom = entry({ namespace: 'acme.rights' });

    expect(splitBase([technical, base, custom])).toEqual({
      base,
      others: [technical, custom],
    });
  });

  it('reports no base entry when the asset has none', () => {
    const technical = entry({ namespace: 'technical.video' });
    expect(splitBase([technical])).toEqual({ base: null, others: [technical] });
    expect(splitBase([])).toEqual({ base: null, others: [] });
  });
});
