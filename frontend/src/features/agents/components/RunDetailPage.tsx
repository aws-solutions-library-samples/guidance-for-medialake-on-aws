/**
 * Run detail.
 *
 * Header from `GET /agents/runs/{runId}` (status, reason, model, tokens, cost),
 * a timeline from `GET /agents/runs/{runId}/events`, and one RunStepInspector
 * for the selected tool step. A step is one tool call, named by its
 * `toolCallId`. `initialStepId` opens a step directly (from a chat step row).
 */
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Badge, Button, Skeleton, Surface } from '@/shared/components/ui/primitives';
import { RunStepInspector } from './RunStepInspector';

interface RunView {
  id: string;
  kind?: string;
  status: string;
  terminalReason?: string | null;
  agentId?: string | null;
  modelProfileId?: string | null;
  startedAt?: string | null;
  endedAt?: string | null;
  usageSummary?: {
    inputTokens?: number;
    outputTokens?: number;
    cost?: number | string | null;
    currency?: string | null;
    pricePending?: boolean;
  };
}

interface RunEvent {
  sequence: number;
  type: string;
  occurredAt?: string;
  payload?: Record<string, unknown> | null;
}

const httpStatus = (error: unknown): number | undefined => {
  const s = (error as { status?: unknown } | null)?.status;
  return typeof s === 'number' ? s : undefined;
};

const STEP_EVENTS = new Set(['ToolInvocationStarted', 'ToolInvocationCompleted']);

export function RunDetailPage({ runId, initialStepId }: { runId: string; initialStepId?: string }) {
  const { t } = useI18n(['agents']);
  const [stepId, setStepId] = useState<string | undefined>(initialStepId);

  const run = useQuery({
    queryKey: ['agents', 'runs', runId],
    queryFn: async () =>
      (await api.get<{ data: RunView }>(`agents/runs/${encodeURIComponent(runId)}`)).data,
    retry: (count, error) => ![403, 404].includes(httpStatus(error) ?? 0) && count < 2,
  });
  const events = useQuery({
    queryKey: ['agents', 'runs', runId, 'events'],
    queryFn: async () =>
      (
        await api.get<{ data: { items: RunEvent[] } }>(
          `agents/runs/${encodeURIComponent(runId)}/events`,
          { searchParams: { fromSequence: '0', pageSize: '100' } }
        )
      ).data.items,
    enabled: run.isSuccess,
  });

  const steps = useMemo(() => {
    const seen = new Map<string, string>();
    for (const e of events.data ?? []) {
      const id = e.payload?.toolCallId;
      if (STEP_EVENTS.has(e.type) && typeof id === 'string' && !seen.has(id)) {
        seen.set(id, String(e.payload?.toolName ?? id));
      }
    }
    return [...seen.entries()].map(([id, name]) => ({ id, name }));
  }, [events.data]);

  if (run.isPending) {
    return (
      <main className="p-6" aria-busy="true">
        <Skeleton variant="rectangular" height="10rem" />
      </main>
    );
  }
  if (run.isError) {
    const status = httpStatus(run.error);
    return (
      <main className="p-6">
        <p role={status === 403 || status === 404 ? 'status' : 'alert'}>
          {status === 403 || status === 404
            ? t('agents:RUN_DETAIL.UNAVAILABLE', {
                defaultValue: "This run isn't available to you.",
              })
            : t('agents:RUN_DETAIL.LOAD_FAILED', { defaultValue: "This run couldn't load." })}
        </p>
        {status !== 403 && status !== 404 && (
          <Button variant="outline" size="sm" onPress={() => void run.refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        )}
      </main>
    );
  }

  const r = run.data;
  const usage = r.usageSummary ?? {};
  const cost =
    usage.cost == null
      ? usage.pricePending
        ? t('agents:RUN_DETAIL.PRICE_PENDING', { defaultValue: 'Price pending' })
        : '—'
      : `${usage.cost} ${usage.currency ?? ''}`.trim();

  return (
    <main className="flex flex-col gap-4 p-6">
      <header className="flex flex-wrap items-center gap-3">
        <h1 className="text-lg font-semibold">
          {t('agents:RUN_DETAIL.TITLE', { defaultValue: 'Run {{id}}', id: r.id })}
        </h1>
        <Badge>{r.status}</Badge>
      </header>
      <Surface className="rounded-lg p-4">
        <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
          <dt className="opacity-70">
            {t('agents:RUN_DETAIL.REASON', { defaultValue: 'Reason' })}
          </dt>
          <dd>{r.terminalReason ?? '—'}</dd>
          <dt className="opacity-70">{t('agents:RUN_DETAIL.MODEL', { defaultValue: 'Model' })}</dt>
          <dd>{r.modelProfileId ?? '—'}</dd>
          <dt className="opacity-70">
            {t('agents:RUN_DETAIL.TOKENS', { defaultValue: 'Tokens' })}
          </dt>
          <dd>
            {t('agents:RUN_DETAIL.TOKENS_VALUE', {
              defaultValue: '{{input}} in, {{output}} out',
              input: usage.inputTokens ?? 0,
              output: usage.outputTokens ?? 0,
            })}
          </dd>
          <dt className="opacity-70">{t('agents:RUN_DETAIL.COST', { defaultValue: 'Cost' })}</dt>
          <dd>{cost}</dd>
        </dl>
      </Surface>
      <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <section aria-label={t('agents:RUN_DETAIL.TIMELINE', { defaultValue: 'Timeline' })}>
          <h2 className="mb-2 font-medium">
            {t('agents:RUN_DETAIL.TIMELINE', { defaultValue: 'Timeline' })}
          </h2>
          {events.isPending ? (
            <Skeleton variant="rectangular" height="6rem" />
          ) : events.isError ? (
            <p role="alert">
              {t('agents:RUN_DETAIL.EVENTS_FAILED', {
                defaultValue: "The timeline couldn't load.",
              })}
            </p>
          ) : (
            <ol className="flex flex-col gap-1 text-sm">
              {(events.data ?? []).map((e) => (
                <li key={e.sequence} className="flex gap-2">
                  <span className="tabular-nums opacity-60">{e.sequence}</span>
                  <span>{e.type}</span>
                </li>
              ))}
            </ol>
          )}
          {steps.length > 0 && (
            <>
              <h2 className="mb-2 mt-4 font-medium">
                {t('agents:RUN_DETAIL.STEPS', { defaultValue: 'Tool steps' })}
              </h2>
              <ul className="flex flex-col gap-1">
                {steps.map((s) => (
                  <li key={s.id}>
                    <Button
                      variant={s.id === stepId ? 'primary' : 'ghost'}
                      size="sm"
                      aria-pressed={s.id === stepId}
                      onPress={() => setStepId(s.id)}
                    >
                      {s.name}
                    </Button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
        <div>
          {stepId ? (
            <RunStepInspector runId={runId} stepId={stepId} />
          ) : (
            <p className="text-sm opacity-70">
              {t('agents:RUN_DETAIL.PICK_STEP', {
                defaultValue: 'Pick a tool step to see its content.',
              })}
            </p>
          )}
        </div>
      </div>
    </main>
  );
}
