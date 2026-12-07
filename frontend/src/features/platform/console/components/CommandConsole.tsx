/**
 * CommandConsole — free-form OpenSearch (Dev Tools) and Neptune openCypher
 * consoles. Read-only by default; mutating commands are rejected server-side.
 */

import { useState } from 'react';
import { AlertTriangle, Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Surface,
  Switch,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { useRunNeptuneQuery, useRunOpenSearchQuery } from '../api';
import type { ServiceId } from '../types';
import { CodeEditor } from './CodeEditor';
import { ResultViewer } from './ResultViewer';

const OS_METHODS: { key: string }[] = [
  { key: 'GET' },
  { key: 'POST' },
  { key: 'PUT' },
  { key: 'DELETE' },
  { key: 'HEAD' },
];

const OS_READ_POST_SEGMENTS = [
  '_search',
  '_count',
  '_msearch',
  '_mget',
  '_analyze',
  '_field_caps',
  '_explain',
  '_validate',
  '_cat',
  '_render',
];

function looksMutatingOpenSearch(method: string, path: string): boolean {
  const verb = method.toUpperCase();
  if (verb === 'GET' || verb === 'HEAD') return false;
  if (verb === 'POST') {
    const segments = path.split('?')[0].split('/').filter(Boolean);
    return !segments.some((segment) => OS_READ_POST_SEGMENTS.includes(segment));
  }
  return true;
}

function looksMutatingCypher(query: string): boolean {
  return /\b(CREATE|MERGE|DELETE|SET|REMOVE|DETACH|DROP)\b/i.test(query);
}

function tryParseJsonBody(text: string): unknown {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  try {
    return JSON.parse(trimmed);
  } catch {
    // Fall back to raw text for NDJSON bodies (_bulk / _msearch).
    return trimmed;
  }
}

interface CommandConsoleProps {
  service: ServiceId;
}

export function CommandConsole({ service }: CommandConsoleProps) {
  const { t } = useI18n('settings');

  const osMutation = useRunOpenSearchQuery();
  const neptuneMutation = useRunNeptuneQuery();

  const [method, setMethod] = useState('GET');
  const [path, setPath] = useState('');
  const [bodyText, setBodyText] = useState('');

  const [queryText, setQueryText] = useState('');
  const [parametersText, setParametersText] = useState('');
  const [crossTenant, setCrossTenant] = useState(false);
  const [paramError, setParamError] = useState<string | null>(null);

  const isOpenSearch = service === 'opensearch';
  const activeMutation = isOpenSearch ? osMutation : neptuneMutation;

  const runOpenSearch = () => {
    osMutation.mutate({ method, path: path.trim(), body: tryParseJsonBody(bodyText) });
  };

  const runNeptune = () => {
    setParamError(null);
    let parameters: Record<string, unknown> | undefined;
    const trimmed = parametersText.trim();
    if (trimmed) {
      try {
        const parsed: unknown = JSON.parse(trimmed);
        if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
          throw new Error('not an object');
        }
        parameters = parsed as Record<string, unknown>;
      } catch {
        setParamError(t('SERVICE_CONSOLE.CONSOLE.INVALID_PARAMS'));
        return;
      }
    }
    neptuneMutation.mutate({ query: queryText, parameters, crossTenant });
  };

  const showMutationWarning = isOpenSearch
    ? Boolean(path.trim()) && looksMutatingOpenSearch(method, path)
    : Boolean(queryText.trim()) && looksMutatingCypher(queryText);

  const runDisabled = activeMutation.isPending || (isOpenSearch ? !path.trim() : !queryText.trim());

  return (
    <Surface variant="panel">
      <Surface.Header>
        <h3 className="text-lg font-semibold text-text">
          {isOpenSearch
            ? t('SERVICE_CONSOLE.CONSOLE.OS_TITLE')
            : t('SERVICE_CONSOLE.CONSOLE.NEPTUNE_TITLE')}
        </h3>
        <p className="mt-1 text-sm text-text-secondary">
          {isOpenSearch
            ? t('SERVICE_CONSOLE.CONSOLE.OS_DESC')
            : t('SERVICE_CONSOLE.CONSOLE.NEPTUNE_DESC')}
        </p>
      </Surface.Header>
      <Surface.Body>
        <div className="space-y-3">
          {isOpenSearch ? (
            <>
              <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
                <div className="w-32 shrink-0">
                  <Select
                    label={t('SERVICE_CONSOLE.CONSOLE.METHOD')}
                    items={OS_METHODS}
                    selectedKey={method}
                    onSelectionChange={ignoreCleared(setMethod)}
                  >
                    {(item) => <SelectItem id={item.key}>{item.key}</SelectItem>}
                  </Select>
                </div>
                <div className="flex-1">
                  <Input
                    label={t('SERVICE_CONSOLE.CONSOLE.PATH')}
                    value={path}
                    onChange={setPath}
                    placeholder={t('SERVICE_CONSOLE.CONSOLE.PATH_PLACEHOLDER')}
                    aria-label={t('SERVICE_CONSOLE.CONSOLE.PATH')}
                  />
                </div>
              </div>
              <div>
                <p className="mb-1 text-sm font-medium text-text">
                  {t('SERVICE_CONSOLE.CONSOLE.BODY')}
                </p>
                <CodeEditor
                  value={bodyText}
                  onChange={setBodyText}
                  language="json"
                  height={200}
                  ariaLabel={t('SERVICE_CONSOLE.CONSOLE.BODY')}
                />
              </div>
            </>
          ) : (
            <>
              <div>
                <p className="mb-1 text-sm font-medium text-text">
                  {t('SERVICE_CONSOLE.CONSOLE.QUERY')}
                </p>
                <CodeEditor
                  value={queryText}
                  onChange={setQueryText}
                  language="cypher"
                  height={200}
                  ariaLabel={t('SERVICE_CONSOLE.CONSOLE.QUERY')}
                />
              </div>
              <div>
                <p className="mb-1 text-sm font-medium text-text">
                  {t('SERVICE_CONSOLE.CONSOLE.PARAMETERS')}
                </p>
                <CodeEditor
                  value={parametersText}
                  onChange={setParametersText}
                  language="json"
                  height={120}
                  ariaLabel={t('SERVICE_CONSOLE.CONSOLE.PARAMETERS')}
                />
                {paramError && <p className="mt-1 text-xs text-danger">{paramError}</p>}
              </div>
              <Switch isSelected={crossTenant} onChange={setCrossTenant}>
                {t('SERVICE_CONSOLE.CONSOLE.CROSS_TENANT')}
              </Switch>
            </>
          )}

          {showMutationWarning && (
            <div className="flex items-start gap-2 rounded-lg border border-status-warning-text/25 bg-status-warning-bg p-2.5 text-xs text-status-warning-text">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{t('SERVICE_CONSOLE.CONSOLE.MUTATION_WARNING')}</span>
            </div>
          )}

          <div className="flex justify-end">
            <Button
              variant="primary"
              size="sm"
              onPress={isOpenSearch ? runOpenSearch : runNeptune}
              isDisabled={runDisabled}
            >
              <Play className="mr-1 h-3.5 w-3.5" />
              {activeMutation.isPending
                ? t('SERVICE_CONSOLE.CONSOLE.RUNNING')
                : t('SERVICE_CONSOLE.CONSOLE.RUN')}
            </Button>
          </div>

          <ResultViewer
            result={activeMutation.data}
            isLoading={activeMutation.isPending}
            error={activeMutation.error}
          />
        </div>
      </Surface.Body>
    </Surface>
  );
}
