/**
 * localizedManifestText: authored node text in the reader's language.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import process from 'node:process';
import { afterEach, describe, expect, it } from 'vitest';
import i18n from '@/i18n/i18n';
import type { NodeFieldDescriptor, NodeSummary, NodeVersion } from '../../api/nodeTypes';
import {
  localizeParameters,
  localizeSummary,
  localizeVersion,
  localizedPresetText,
  localizedReadme,
  localizedReleaseNotes,
  manifestNamespace,
  manifestText,
  manifestTextPaths,
  registerManifestText,
  resetManifestText,
} from '../localizedManifestText';

const FR = {
  title: 'Envoyer un webhook',
  summary: 'Publie un événement JSON.',
  'parameters.fail_on_error.label': "Échouer en cas d'erreur",
  'parameters.fail_on_error.help': 'Si une réponse 4xx fait échouer l’étape.',
  'parameters.fail_on_error.decides_failure.when_true': 'Ce nœud échoue aussi sur une 4xx',
  'parameters.mode.options.a/b': 'Option A/B',
  'parameters.mode.derived.rules.0.reason': 'Raison de la règle',
  'parameters.group.children.inner.label': 'Intérieur',
  'connections.outputs.rejected.label': 'Refusé',
  'connections.outputs.rejected.output_schema.status_code.description': 'Le statut HTTP',
  'release.notes': 'Notes en français',
};

function version(): NodeVersion {
  return {
    nodeId: 'send-webhook',
    version: '1.0.1',
    runtime: 'python3.13',
    category: 'flow',
    title: 'Send Webhook',
    summary: 'Posts a JSON event.',
    description: 'POSTs a JSON event to an HTTPS URL.',
    icon: 'webhook',
    executionPattern: 'lambda',
    maxRetries: 3,
    artifactPath: '',
    configSchema: {},
    deprecated: false,
    createdAt: '',
    readmeMarkdown: '# Send Webhook',
    readmeTranslations: { fr: '# Envoyer un webhook' },
    translations: { fr: FR },
    parameters: [
      {
        name: 'fail_on_error',
        type: 'boolean',
        label: 'Fail on error',
        required: false,
        help: 'Whether a 4xx answer fails the step.',
        default: true,
        decidesFailure: {
          whenTrue: 'This node also fails on a 4xx',
          whenFalse: 'A 4xx goes to Rejected',
        },
      },
      {
        name: 'mode',
        type: 'select',
        label: 'Mode',
        required: false,
        placeholder: '{{nodes.x.output.y}}',
        options: [{ value: 'a/b', label: 'Option A/B' }],
        derived: {
          rules: [{ when: { field: 'x', equals: 1 }, value: 'a/b', reason: 'Rule reason' }],
          otherwise: { value: 'a/b', reason: 'Otherwise' },
        },
      },
      {
        name: 'group',
        type: 'group',
        label: 'Group',
        required: false,
        children: [{ name: 'inner', type: 'text', label: 'Inner', required: false }],
      },
    ] as unknown as NodeFieldDescriptor[],
    connections: {
      inputs: [{ name: 'input', label: 'Input' }],
      outputs: [
        {
          name: 'rejected',
          label: 'Rejected',
          outputSchema: [{ path: 'status_code', type: 'number', description: 'The HTTP status' }],
        },
      ],
    },
  } as NodeVersion;
}

afterEach(async () => {
  resetManifestText();
  await i18n.changeLanguage('en');
});

describe('manifestTextPaths', () => {
  it('names every text by path, option values verbatim and group children nested', () => {
    const paths = manifestTextPaths(version());
    expect(paths['parameters.mode.options.a/b']).toBe('Option A/B');
    expect(paths['parameters.mode.derived.rules.0.reason']).toBe('Rule reason');
    expect(paths['parameters.mode.derived.otherwise.reason']).toBe('Otherwise');
    expect(paths['parameters.group.children.inner.label']).toBe('Inner');
    expect(paths['parameters.fail_on_error.decides_failure.when_false']).toBe(
      'A 4xx goes to Rejected'
    );
    expect(paths['connections.outputs.rejected.output_schema.status_code.description']).toBe(
      'The HTTP status'
    );
  });

  it('agrees with the paths a shipped locale file translates (the gate registry)', () => {
    const root = join(process.cwd(), '..', 'extensions', 'nodes', 'generate-embeddings', '1.0.0');
    const manifest = JSON.parse(readFileSync(join(root, 'node-manifest.json'), 'utf8'));
    const fr = JSON.parse(readFileSync(join(root, 'locales', 'fr.json'), 'utf8')) as Record<
      string,
      string
    >;
    // The wire camelizes parameter keys; mirror what the API sends.
    const camel = (s: string) => s.replace(/_([a-z])/g, (_, c: string) => c.toUpperCase());
    const deep = (v: unknown): unknown =>
      Array.isArray(v)
        ? v.map(deep)
        : v && typeof v === 'object'
          ? Object.fromEntries(Object.entries(v).map(([k, x]) => [camel(k), deep(x)]))
          : v;
    const served = {
      ...manifest,
      parameters: deep(manifest.parameters),
      connections: manifest.connections,
    } as NodeVersion;
    const expected = Object.keys(fr)
      .filter((k) => k !== 'release.notes')
      .sort();
    expect(Object.keys(manifestTextPaths(served)).sort()).toEqual(expected);
  });
});

describe('manifestText', () => {
  it('reads the language, falls back to English per key, and never interpolates', () => {
    const ns = manifestNamespace('send-webhook', '1.0.1');
    registerManifestText(ns, manifestTextPaths(version()), version().translations);
    expect(manifestText(ns, 'title', 'Send Webhook', 'fr')).toBe('Envoyer un webhook');
    expect(manifestText(ns, 'description', 'POSTs a JSON event to an HTTPS URL.', 'fr')).toBe(
      'POSTs a JSON event to an HTTPS URL.'
    );
    expect(manifestText(ns, 'parameters.mode.placeholder', '{{nodes.x.output.y}}', 'fr')).toBe(
      '{{nodes.x.output.y}}'
    );
    expect(manifestText(ns, 'title', 'Send Webhook', 'en')).toBe('Send Webhook');
  });

  it('translates an untranslated key-shaped string as an app key', () => {
    const appT = (k: string) => `app:${k}`;
    expect(manifestText('ns', 'title', 'NODES.TITLE', 'fr', appT)).toBe('app:NODES.TITLE');
  });

  it('prefers a served translation over a key-shaped English label', () => {
    const ns = manifestNamespace('n', '1.0.0');
    registerManifestText(
      ns,
      { 'parameters.url.label': 'URL' },
      { fr: { 'parameters.url.label': 'Adresse' } }
    );
    const appT = (k: string) => `app:${k}`;
    expect(manifestText(ns, 'parameters.url.label', 'URL', 'fr', appT)).toBe('Adresse');
    expect(manifestText(ns, 'parameters.url.label', 'URL', 'en', appT)).toBe('app:URL');
  });

  it('switching language needs no new data', async () => {
    const ns = manifestNamespace('send-webhook', '1.0.1');
    registerManifestText(ns, manifestTextPaths(version()), version().translations);
    await i18n.changeLanguage('fr');
    expect(manifestText(ns, 'title', 'Send Webhook', 'fr')).toBe('Envoyer un webhook');
    await i18n.changeLanguage('en');
    expect(manifestText(ns, 'title', 'Send Webhook', 'en')).toBe('Send Webhook');
  });
});

describe('localizeVersion', () => {
  it('replaces text only, keeping names, values and the English title', () => {
    const v = version();
    const fr = localizeVersion(v, 'fr');
    expect(fr.title).toBe('Envoyer un webhook');
    expect(fr.englishTitle).toBe('Send Webhook');
    expect(fr.summary).toBe('Publie un événement JSON.');
    expect(fr.readmeMarkdown).toBe('# Envoyer un webhook');
    const [fail, mode, group] = fr.parameters!;
    expect(fail!.name).toBe('fail_on_error');
    expect(fail!.default).toBe(true);
    expect(fail!.label).toBe("Échouer en cas d'erreur");
    expect(fail!.decidesFailure).toEqual({
      whenTrue: 'Ce nœud échoue aussi sur une 4xx',
      whenFalse: 'A 4xx goes to Rejected',
    });
    expect((mode as { options: { value: string; label: string }[] }).options[0]).toEqual({
      value: 'a/b',
      label: 'Option A/B',
    });
    expect(
      (mode!.derived as { rules: { value: string; reason: string }[] }).rules[0]
    ).toMatchObject({
      value: 'a/b',
      reason: 'Raison de la règle',
    });
    expect((group as { children: { label: string }[] }).children[0]!.label).toBe('Intérieur');
    expect(fr.connections.outputs[0]!.label).toBe('Refusé');
    expect(fr.connections.outputs[0]!.outputSchema![0]!.description).toBe('Le statut HTTP');
    // The source is untouched.
    expect(v.parameters![0]!.label).toBe('Fail on error');
  });

  it('localizes parameters held elsewhere (the panel draft) against the same namespace', () => {
    localizeVersion(version(), 'fr');
    const [fail] = localizeParameters(
      version().parameters!,
      manifestNamespace('send-webhook', '1.0.1'),
      'fr'
    );
    expect(fail!.help).toBe('Si une réponse 4xx fait échouer l’étape.');
  });
});

describe('the other surfaces', () => {
  it('keeps a list row English in `title` and shows `displayTitle`', () => {
    const node = {
      nodeId: 'send-webhook',
      category: 'flow',
      title: 'Send Webhook',
      summary: 'Posts a JSON event.',
      description: 'POSTs.',
      icon: '',
      latestVersion: '1.0.1',
      deprecated: false,
      executionPattern: 'lambda',
      tags: [],
      updatedAt: '',
      summaryTranslations: {
        fr: { title: 'Envoyer un webhook', 'connections.outputs.rejected.label': 'Refusé' },
      },
      connections: { inputs: [], outputs: [{ name: 'rejected', label: 'Rejected' }] },
    } as unknown as NodeSummary;
    const fr = localizeSummary(node, 'fr');
    expect(fr.title).toBe('Send Webhook');
    expect(fr.displayTitle).toBe('Envoyer un webhook');
    expect(fr.connections!.outputs[0]!.label).toBe('Refusé');
    expect(fr.summary).toBe('Posts a JSON event.');
  });

  it('picks the README, the release notes and preset text in the language', () => {
    expect(localizedReadme('# EN', { fr: '# FR' }, 'fr')).toBe('# FR');
    expect(localizedReadme('# EN', { fr: '# FR' }, 'en')).toBe('# EN');
    expect(localizedReleaseNotes({ releaseNotes: 'EN', translations: { fr: FR } }, 'fr')).toBe(
      'Notes en français'
    );
    expect(localizedReleaseNotes({ releaseNotes: 'EN' }, 'fr')).toBe('EN');
    expect(
      localizedPresetText(
        { name: 'Fast', description: 'Quick', translations: { fr: { name: 'Rapide' } } },
        'fr'
      )
    ).toEqual({ name: 'Rapide', description: 'Quick' });
  });
});
