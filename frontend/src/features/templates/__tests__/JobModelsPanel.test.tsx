/**
 * The job page says which self-hosted models an import waits for, and why one failed.
 * Rendered against the real English locale, so a missing key fails here.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const EN: Record<string, unknown> = JSON.parse(
  readFileSync(join(here, '..', '..', '..', 'i18n', 'locales', 'en', 'templates.json'), 'utf8')
);

function translate(key: string, options?: Record<string, unknown>): string {
  const path = key.replace(/^templates:/, '').split('.');
  let node: unknown = EN;
  for (const segment of path) {
    if (typeof node !== 'object' || node === null) return key;
    node = (node as Record<string, unknown>)[segment];
  }
  if (typeof node !== 'string') return key;
  return node.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
}

const i18nStub = {
  t: translate,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};

vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

import { JobModelsPanel } from '../components/JobModelsPanel';
import { JobResourceTable } from '../components/JobResourceTable';
import type { JobModelState, JobResourceRow } from '../types';

const MODELS: JobModelState[] = [
  {
    modelId: 'sat-3l-sm-onnx',
    versionRange: '>=1.0.0 <2.0.0',
    requiredBy: ['pipeline.diarization.native'],
    state: 'waiting',
  },
  { modelId: 'whisper-small-onnx', state: 'ready', version: '1.0.0' },
  { modelId: 'allin1-structure', state: 'failed', reason: 'admin_required' },
];

describe('JobModelsPanel', () => {
  it('lists each model with its state and why a failed one failed', () => {
    render(<JobModelsPanel models={MODELS} settled={false} />);
    expect(screen.getByTestId('job-model-sat-3l-sm-onnx')).toHaveTextContent(
      'installing, the pipelines that need it turn on when it is ready'
    );
    expect(screen.getByTestId('job-model-sat-3l-sm-onnx')).toHaveTextContent(
      'needed by pipeline.diarization.native'
    );
    expect(screen.getByTestId('job-model-whisper-small-onnx')).toHaveTextContent('ready');
    expect(screen.getByTestId('job-model-allin1-structure')).toHaveTextContent(
      'did not become ready — only a platform administrator can install or upgrade it'
    );
  });

  it('says a model is no longer watched once the job has stopped', () => {
    render(<JobModelsPanel models={MODELS.slice(0, 1)} settled />);
    expect(screen.getByTestId('job-model-sat-3l-sm-onnx')).toHaveTextContent(
      'this import stopped waiting'
    );
  });

  it('renders nothing when the import needs no model', () => {
    const { container } = render(<JobModelsPanel models={[]} settled={false} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('a held-back resource row', () => {
  it('names the models it waits for', () => {
    const row = {
      resourceLogicalId: 'pipeline.diarization.native',
      status: 'created_inactive',
      createStatus: 'created_inactive',
      rollbackStatus: 'none',
      runtimeResourceId: 'p-1',
      waitingForModels: ['sat-3l-sm-onnx'],
    } as JobResourceRow;
    render(<JobResourceTable rows={[row]} />);
    expect(screen.getByTestId('job-row-waiting-for-models')).toHaveTextContent(
      'Off until sat-3l-sm-onnx is ready'
    );
  });
});
