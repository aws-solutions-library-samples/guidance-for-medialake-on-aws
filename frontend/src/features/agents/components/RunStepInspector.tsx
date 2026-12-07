/**
 * RunStepInspector: one run step's recorded documents.
 *
 * Reads `GET /agents/runs/{runId}/steps/{stepId}/documents`. The tabs come
 * from the documents present (Arguments, Result, Model request, Model
 * response, Error). A 403 hides the tabs. A document recorded while
 * RECORD_RUN_CONTENT was off says "not recorded"; one past its
 * retention window, or a run whose tombstone stands, says "expired".
 */
import { useQuery } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Skeleton, Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';

export type StepDocumentKind =
  | 'arguments'
  | 'result'
  | 'model-request'
  | 'model-response'
  | 'error';

export interface StepDocument {
  kind: StepDocumentKind;
  recorded: boolean;
  retained: boolean;
  content?: string | null;
  contentType?: string | null;
  sizeBytes?: number | null;
  url?: string | null;
}

export interface StepDocumentsView {
  runId: string;
  stepId: string;
  retained: boolean;
  documents: StepDocument[];
}

const KIND_ORDER: StepDocumentKind[] = [
  'arguments',
  'result',
  'model-request',
  'model-response',
  'error',
];

const KIND_LABEL: Record<StepDocumentKind, [string, string]> = {
  arguments: ['agents:RUN_DETAIL.TAB_ARGUMENTS', 'Arguments'],
  result: ['agents:RUN_DETAIL.TAB_RESULT', 'Result'],
  'model-request': ['agents:RUN_DETAIL.TAB_MODEL_REQUEST', 'Model request'],
  'model-response': ['agents:RUN_DETAIL.TAB_MODEL_RESPONSE', 'Model response'],
  error: ['agents:RUN_DETAIL.TAB_ERROR', 'Error'],
};

const httpStatus = (error: unknown): number | undefined => {
  const s = (error as { status?: unknown } | null)?.status;
  return typeof s === 'number' ? s : undefined;
};

function pretty(content: string): string {
  try {
    return JSON.stringify(JSON.parse(content), null, 2);
  } catch {
    return content;
  }
}

export function RunStepInspector({ runId, stepId }: { runId: string; stepId: string }) {
  const { t } = useI18n(['agents']);
  const docs = useQuery({
    queryKey: ['agents', 'runs', runId, 'steps', stepId, 'documents'],
    queryFn: async () =>
      (
        await api.get<{ data: StepDocumentsView }>(
          `agents/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(stepId)}/documents`
        )
      ).data,
    retry: (count, error) => ![403, 404].includes(httpStatus(error) ?? 0) && count < 2,
  });

  const label = t('agents:RUN_DETAIL.INSPECTOR', { defaultValue: 'Step content' });

  if (docs.isPending) {
    return (
      <section aria-label={label} aria-busy="true">
        <Skeleton variant="rectangular" height="6rem" />
      </section>
    );
  }
  if (docs.isError) {
    const status = httpStatus(docs.error);
    return (
      <section aria-label={label}>
        <p role="status" tabIndex={0}>
          {status === 403
            ? t('agents:RUN_DETAIL.CONTENT_FORBIDDEN', {
                defaultValue: "You can't see this step's content.",
              })
            : status === 404
              ? t('agents:RUN_DETAIL.CONTENT_EXPIRED', {
                  defaultValue: 'This content has expired.',
                })
              : t('agents:RUN_DETAIL.CONTENT_FAILED', {
                  defaultValue: "This step's content couldn't load.",
                })}
        </p>
      </section>
    );
  }

  const view = docs.data;
  if (!view.retained) {
    return (
      <section aria-label={label}>
        <p role="status">
          {t('agents:RUN_DETAIL.CONTENT_EXPIRED', { defaultValue: 'This content has expired.' })}
        </p>
      </section>
    );
  }
  const documents = KIND_ORDER.map((k) => view.documents.find((d) => d.kind === k)).filter(
    (d): d is StepDocument => !!d
  );
  if (documents.length === 0) {
    return (
      <section aria-label={label}>
        <p role="status">
          {t('agents:RUN_DETAIL.NOT_RECORDED', { defaultValue: "Content wasn't recorded." })}
        </p>
      </section>
    );
  }

  return (
    <section aria-label={label}>
      <Tabs defaultSelectedKey={documents[0].kind}>
        <TabList aria-label={label} className="gap-1">
          {documents.map((d) => (
            <Tab key={d.kind} id={d.kind}>
              {t(KIND_LABEL[d.kind][0], { defaultValue: KIND_LABEL[d.kind][1] })}
            </Tab>
          ))}
        </TabList>
        {documents.map((d) => (
          <TabPanel key={d.kind} id={d.kind} className="pt-2">
            {!d.recorded ? (
              <p role="status">
                {t('agents:RUN_DETAIL.DOC_NOT_RECORDED', { defaultValue: 'not recorded' })}
              </p>
            ) : !d.retained ? (
              <p role="status">{t('agents:RUN_DETAIL.DOC_EXPIRED', { defaultValue: 'expired' })}</p>
            ) : d.content != null ? (
              <pre className="max-h-96 overflow-auto rounded bg-black/5 p-2 text-xs" tabIndex={0}>
                {pretty(d.content)}
              </pre>
            ) : d.url ? (
              <a href={d.url} target="_blank" rel="noreferrer noopener" className="underline">
                {t('agents:RUN_DETAIL.DOWNLOAD', { defaultValue: 'Open the full document' })}
              </a>
            ) : (
              <p role="status">
                {t('agents:RUN_DETAIL.DOC_NOT_RECORDED', { defaultValue: 'not recorded' })}
              </p>
            )}
          </TabPanel>
        ))}
      </Tabs>
    </section>
  );
}
