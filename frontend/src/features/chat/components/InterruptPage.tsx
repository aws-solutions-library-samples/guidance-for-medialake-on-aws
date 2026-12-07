/**
 * Interrupt page.
 *
 * Loads `GET /agents/interrupts/{interruptId}`; a 403 or 404 says only "This
 * request isn't available to you". By kind:
 * - approval: the chat's ApprovalCard at page width (an approval's interrupt id
 *   is its action id). After the decision the page says how the run continues,
 *   from the answer's `resume`.
 * - input: on a chat run the answer belongs in the chat, so the page links to
 *   it. Otherwise InputRequestCard posts `POST /agents/runs/{runId}/input`.
 * - authorization: the sign-in completes from the chat or the Me page;
 *   the page says so.
 * An answered, expired or abandoned interrupt shows its outcome, read-only.
 */
import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { useQuery } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Button, Skeleton, Surface } from '@/shared/components/ui/primitives';
import { ApprovalCard, InputRequestCard, type DecisionOutcome } from '../parts/InterruptCards';
import type { MessagePart } from '../parts/partRegistry';

export interface InterruptView {
  interruptId: string;
  runId: string;
  kind: 'approval' | 'input' | 'authorization';
  status: 'open' | 'answered' | 'abandoned' | 'expired';
  message: string;
  responseSchema?: Record<string, unknown> | null;
  expiresAt?: string;
}

interface RunView {
  id: string;
  kind?: string;
  sessionId?: string | null;
}

const httpStatus = (error: unknown): number | undefined => {
  const s = (error as { status?: unknown } | null)?.status;
  return typeof s === 'number' ? s : undefined;
};

const part = (type: string, payload: Record<string, unknown>): MessagePart =>
  ({ id: `s18-${type}`, type, version: '1.0.0', payload }) as MessagePart;

export function InterruptPage({ interruptId }: { interruptId: string }) {
  const { t } = useI18n(['chat']);
  const [outcome, setOutcome] = useState<DecisionOutcome | null>(null);
  const [answered, setAnswered] = useState(false);
  const [sendFailed, setSendFailed] = useState(false);

  const interrupt = useQuery({
    queryKey: ['agents', 'interrupts', interruptId],
    queryFn: async () =>
      (
        await api.get<{ data: InterruptView }>(
          `agents/interrupts/${encodeURIComponent(interruptId)}`
        )
      ).data,
    retry: (count, error) => ![403, 404].includes(httpStatus(error) ?? 0) && count < 2,
  });

  const runId = interrupt.data?.runId;
  // The run is optional context: it tells a chat run apart and gives its link.
  const run = useQuery({
    queryKey: ['agents', 'runs', runId],
    queryFn: async () =>
      (await api.get<{ data: RunView }>(`agents/runs/${encodeURIComponent(runId ?? '')}`)).data,
    enabled: !!runId,
    retry: false,
  });
  const chatSessionId = run.data?.sessionId ?? null;

  const body = (() => {
    if (interrupt.isPending) {
      return (
        <div aria-busy="true" aria-label={t('chat:INTERRUPT.LOADING', { defaultValue: 'Loading' })}>
          <Skeleton variant="rectangular" height="8rem" />
        </div>
      );
    }
    if (interrupt.isError) {
      const status = httpStatus(interrupt.error);
      if (status === 403 || status === 404) {
        return (
          <p role="status">
            {t('chat:INTERRUPT.UNAVAILABLE', {
              defaultValue: "This request isn't available to you.",
            })}
          </p>
        );
      }
      return (
        <div role="alert" className="flex flex-col items-start gap-2">
          <p>{t('chat:INTERRUPT.LOAD_FAILED', { defaultValue: "This request couldn't load." })}</p>
          <Button variant="outline" size="sm" onPress={() => void interrupt.refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </div>
      );
    }

    const view = interrupt.data;
    const chatLink = chatSessionId ? (
      <Link to="/chat/$sessionId" params={{ sessionId: chatSessionId }} className="underline">
        {t('chat:INTERRUPT.OPEN_CHAT', { defaultValue: 'Open the chat' })}
      </Link>
    ) : null;

    if (outcome) {
      const message =
        outcome.resume === 'resume-worker'
          ? t('chat:INTERRUPT.SAVED_CONTINUES', {
              defaultValue: 'Decision saved. The run continues.',
            })
          : run.data?.kind === 'chat' || chatSessionId
            ? t('chat:INTERRUPT.SAVED_CHAT', {
                defaultValue: 'Decision saved. The chat continues when its owner opens it.',
              })
            : t('chat:INTERRUPT.SAVED_CONTINUES', {
                defaultValue: 'Decision saved. The run continues.',
              });
      return (
        <div role="status" className="flex flex-col gap-2">
          <p>{message}</p>
          {chatLink}
        </div>
      );
    }

    if (view.status !== 'open') {
      const key = {
        answered: ['chat:INTERRUPT.ANSWERED', 'This request was answered.'],
        expired: ['chat:INTERRUPT.EXPIRED', 'This request expired.'],
        abandoned: ['chat:INTERRUPT.ABANDONED', 'This request was withdrawn.'],
      }[view.status] ?? ['chat:INTERRUPT.CLOSED', 'This request is closed.'];
      return (
        <div className="flex flex-col gap-2">
          <p className="text-sm">{view.message}</p>
          <p role="status">{t(key[0], { defaultValue: key[1] })}</p>
        </div>
      );
    }

    if (view.kind === 'approval') {
      return (
        <ApprovalCard
          part={part('media.approval', {
            actionId: view.interruptId,
            interruptId: view.interruptId,
            summary: view.message,
            expiresAt: view.expiresAt,
          })}
          onDecided={setOutcome}
        />
      );
    }

    if (view.kind === 'input') {
      if (chatSessionId) {
        return (
          <div className="flex flex-col gap-2">
            <p className="text-sm">{view.message}</p>
            <p role="status">
              {t('chat:INTERRUPT.ANSWER_IN_CHAT', { defaultValue: 'Answer this in the chat.' })}
            </p>
            {chatLink}
          </div>
        );
      }
      if (answered) {
        return (
          <p role="status">
            {t('chat:INTERRUPT.SAVED_CONTINUES', {
              defaultValue: 'Decision saved. The run continues.',
            })}
          </p>
        );
      }
      return (
        <>
          <InputRequestCard
            part={part('media.input', {
              interruptId: view.interruptId,
              message: view.message,
              responseSchema: view.responseSchema ?? undefined,
              expiresAt: view.expiresAt,
            })}
            onAnswer={async (text) => {
              setSendFailed(false);
              try {
                await api.post(
                  `agents/runs/${encodeURIComponent(view.runId)}/input`,
                  { kind: 'message', interruptId: view.interruptId, text },
                  { headers: { 'Idempotency-Key': crypto.randomUUID() } }
                );
                setAnswered(true);
              } catch (error) {
                setSendFailed(true);
                throw error; // keeps InputRequestCard's form open
              }
            }}
          />
          {sendFailed && (
            <p role="alert" className="mt-2 text-xs">
              {t('chat:INTERRUPT.SEND_FAILED', {
                defaultValue: "The answer wasn't sent. Try again.",
              })}
            </p>
          )}
        </>
      );
    }

    return (
      <div className="flex flex-col gap-2">
        <p className="text-sm">{view.message}</p>
        <p role="status">
          {t('chat:INTERRUPT.SIGN_IN_ELSEWHERE', {
            defaultValue: 'Finish this sign-in from the chat or from My agents.',
          })}
        </p>
        {chatLink}
      </div>
    );
  })();

  return (
    <main className="mx-auto flex w-full max-w-2xl flex-col gap-4 p-6">
      <h1 className="text-lg font-semibold">
        {t('chat:INTERRUPT.TITLE', { defaultValue: 'Request from an agent' })}
      </h1>
      <Surface className="rounded-lg p-4">{body}</Surface>
    </main>
  );
}
