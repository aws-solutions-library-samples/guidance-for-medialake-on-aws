/**
 * The interrupt cards.
 *
 * ApprovalCard (`media.approval`): reads the action for its live status,
 * decides through `POST /agents/actions/{actionId}/decision` with the user's
 * own token and a new key, then resumes the run with `{ kind: 'approval' }`.
 * Approve is never the default Enter action.
 *
 * InputRequestCard (`media.input`): builds a form from `responseSchema` (text,
 * number, true-or-false and choice fields only; a field that asks for a secret
 * is never rendered) and resumes with `{ kind: 'message', text }`.
 */
import { useState, type FormEvent } from 'react';
import { useAgUiSubmitInterruptResponses } from '@assistant-ui/react-ag-ui';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { AgentsErrorCode } from '@/shared/api/agentsErrorCodes';
import { Badge, Button, Dialog, Input, Surface } from '@/shared/components/ui/primitives';
import type { PartProps } from './partRegistry';
import { fieldsFromSchema, type SchemaField } from './inputSchema';
import { useFocusComposerAfter } from '../runtime/composerFocus';

interface ActionView {
  id: string;
  status: string;
  summary?: string;
  effectClass?: string;
  decidedBy?: string | null;
  decidedAt?: string | null;
  decision?: 'approve' | 'reject' | null;
}

const asString = (v: unknown): string => (typeof v === 'string' ? v : '');

/** Resume from a card when the AG-UI runtime is mounted; a no-op elsewhere (tests, the interrupt page). */
function useResume() {
  try {
    return useAgUiSubmitInterruptResponses();
  } catch {
    return async () => undefined;
  }
}

function errorCode(error: unknown): string | undefined {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === 'string' ? code : undefined;
}

/** What the interrupt page needs back from a decision. */
export interface DecisionOutcome {
  decision: 'approve' | 'reject';
  runId?: string;
  resume?: 'run-input' | 'resume-worker';
}

export interface ApprovalCardProps extends PartProps {
  /** Set on the interrupt page: called after the decision is saved, instead of resuming a stream. */
  onDecided?: (outcome: DecisionOutcome) => void;
}

export function ApprovalCard({ part, onDecided }: ApprovalCardProps) {
  const { t } = useI18n(['chat']);
  const queryClient = useQueryClient();
  const resume = useResume();
  const actionId = asString(part.payload.actionId);
  const interruptId = asString(part.payload.interruptId) || actionId;
  const resources = Array.isArray(part.payload.resources)
    ? (part.payload.resources as unknown[])
    : [];
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);

  const action = useQuery({
    queryKey: ['agents', 'actions', actionId],
    queryFn: async () =>
      (await api.get<{ data: ActionView }>(`agents/actions/${encodeURIComponent(actionId)}`)).data,
    enabled: !!actionId,
    refetchOnWindowFocus: true,
  });

  const status = action.data?.status ?? 'pending';
  const decided = status !== 'pending' && status !== 'awaiting-approval';
  // The decided card shows its outcome, not its buttons: the message box takes the focus.
  // Waiting counts from the first read, so a card restored already decided takes nothing.
  const answered = useFocusComposerAfter(action.data !== undefined && !decided);

  const decide = async (decision: 'approve' | 'reject') => {
    answered();
    setBusy(true);
    setNotice(null);
    try {
      const saved = await api.post<{
        data?: { runId?: string; resume?: DecisionOutcome['resume'] };
      }>(
        `agents/actions/${encodeURIComponent(actionId)}/decision`,
        { decision },
        { headers: { 'Idempotency-Key': crypto.randomUUID() } }
      );
      await queryClient.invalidateQueries({ queryKey: ['agents', 'actions', actionId] });
      if (onDecided) {
        onDecided({ decision, runId: saved?.data?.runId, resume: saved?.data?.resume });
      } else {
        await resume([{ interruptId, status: 'resolved', payload: { kind: 'approval' } }]);
      }
    } catch (error) {
      const code = errorCode(error);
      if (code === AgentsErrorCode.NOT_APPROVER) {
        setNotice(
          t('chat:APPROVAL.NOT_APPROVER', { defaultValue: "You can't approve this request." })
        );
      } else if (
        code === AgentsErrorCode.APPROVAL_EXPIRED ||
        code === AgentsErrorCode.INTERRUPT_NOT_OPEN
      ) {
        setNotice(
          t('chat:APPROVAL.EXPIRED', { defaultValue: 'This request expired. Ask again to retry.' })
        );
        void action.refetch();
      } else {
        setNotice(
          t('chat:APPROVAL.FAILED', { defaultValue: "The decision wasn't saved. Try again." })
        );
      }
    } finally {
      setBusy(false);
    }
  };

  const summary = action.data?.summary || asString(part.payload.summary);
  const effect = action.data?.effectClass || asString(part.payload.effectClass);

  return (
    <Surface
      role="group"
      aria-label={t('chat:APPROVAL.LABEL', { defaultValue: 'Approval required' })}
      className="rounded-lg p-3 text-sm"
    >
      <div className="mb-1 flex items-center gap-2">
        <span className="font-medium">
          {t('chat:APPROVAL.TITLE', { defaultValue: 'Approval required' })}
        </span>
        {effect && <Badge variant="warning">{effect}</Badge>}
      </div>
      {summary && <p className="mb-2">{summary}</p>}
      {asString(part.payload.expiresAt) && (
        <p className="mb-2 text-xs opacity-70">
          {t('chat:APPROVAL.EXPIRES', {
            defaultValue: 'Expires {{when}}',
            when: new Date(asString(part.payload.expiresAt)).toLocaleString(),
          })}
        </p>
      )}
      {decided ? (
        <p role="status" tabIndex={-1}>
          {action.data?.decision === 'reject' || status === 'rejected'
            ? t('chat:APPROVAL.DENIED', { defaultValue: 'Denied' })
            : status === 'expired'
              ? t('chat:APPROVAL.EXPIRED', {
                  defaultValue: 'This request expired. Ask again to retry.',
                })
              : t('chat:APPROVAL.APPROVED', { defaultValue: 'Approved' })}
        </p>
      ) : (
        <div className="flex flex-wrap gap-2">
          {resources.length > 0 && (
            <Button variant="ghost" size="sm" onPress={() => setDetailsOpen(true)}>
              {t('chat:APPROVAL.REVIEW', { defaultValue: 'Review details' })}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            isDisabled={busy}
            onPress={() => void decide('reject')}
          >
            {t('chat:APPROVAL.DENY', { defaultValue: 'Deny' })}
          </Button>
          {/* type="button": approving is never what Enter does. */}
          <Button
            variant="primary"
            size="sm"
            type="button"
            isDisabled={busy}
            onPress={() => void decide('approve')}
          >
            {t('chat:APPROVAL.APPROVE', { defaultValue: 'Approve' })}
          </Button>
        </div>
      )}
      {notice && (
        <p role="alert" className="mt-2 text-xs">
          {notice}
        </p>
      )}
      <Dialog
        isOpen={detailsOpen}
        onClose={() => setDetailsOpen(false)}
        aria-label={t('chat:APPROVAL.RESOURCES', { defaultValue: 'What this changes' })}
      >
        <h2 className="mb-2 font-medium">
          {t('chat:APPROVAL.RESOURCES', { defaultValue: 'What this changes' })}
        </h2>
        <ul className="list-disc pl-5 text-sm">
          {resources.map((r, i) => (
            <li key={i}>{typeof r === 'string' ? r : JSON.stringify(r)}</li>
          ))}
        </ul>
      </Dialog>
    </Surface>
  );
}

export interface InputRequestCardProps extends PartProps {
  /** Set on the interrupt page: sends the answer itself instead of resuming a stream. */
  onAnswer?: (text: string) => Promise<void>;
}

export function InputRequestCard({ part, onAnswer }: InputRequestCardProps) {
  const { t } = useI18n(['chat']);
  const resume = useResume();
  const interruptId = asString(part.payload.interruptId);
  const fields = fieldsFromSchema(part.payload.responseSchema);
  const [values, setValues] = useState<Record<string, string>>({});
  const [answered, setAnswered] = useState<string | null>(null);
  const [missing, setMissing] = useState<string[]>([]);
  const expired =
    asString(part.payload.expiresAt) && new Date(asString(part.payload.expiresAt)) < new Date();

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const empty = fields.filter((f) => f.required && !values[f.name]?.trim()).map((f) => f.name);
    setMissing(empty);
    if (empty.length) return;
    const text =
      fields.length === 0
        ? (values.answer ?? '')
        : JSON.stringify(
            Object.fromEntries(
              fields.map((f) => [
                f.name,
                f.type === 'number'
                  ? Number(values[f.name])
                  : f.type === 'boolean'
                    ? values[f.name] === 'true'
                    : values[f.name],
              ])
            )
          );
    if (onAnswer) {
      try {
        await onAnswer(text);
      } catch {
        return; // the page shows why; the form stays for another try
      }
    } else {
      await resume([{ interruptId, status: 'resolved', payload: { kind: 'message', text } }]);
    }
    setAnswered(text);
  };

  return (
    <Surface
      role="group"
      aria-label={t('chat:INPUT.LABEL', { defaultValue: 'The assistant needs an answer' })}
      className="rounded-lg p-3 text-sm"
    >
      <p className="mb-2">{asString(part.payload.message)}</p>
      {answered !== null ? (
        <p role="status">{answered}</p>
      ) : expired ? (
        <p role="status">{t('chat:INPUT.EXPIRED', { defaultValue: 'This request expired.' })}</p>
      ) : (
        <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-2">
          {(fields.length
            ? fields
            : [
                {
                  name: 'answer',
                  type: 'string',
                  title: t('chat:INPUT.ANSWER', { defaultValue: 'Your answer' }),
                  required: true,
                } as SchemaField,
              ]
          ).map((f) =>
            f.type === 'choice' || f.type === 'boolean' ? (
              <label key={f.name} className="flex flex-col gap-1">
                <span>{f.title}</span>
                <select
                  value={values[f.name] ?? ''}
                  onChange={(e) => setValues((v) => ({ ...v, [f.name]: e.target.value }))}
                  aria-invalid={missing.includes(f.name)}
                >
                  <option value="" />
                  {(f.type === 'boolean' ? ['true', 'false'] : (f.options ?? [])).map((o) => (
                    <option key={o} value={o}>
                      {o}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <Input
                key={f.name}
                label={f.title}
                type={f.type === 'number' ? 'number' : 'text'}
                value={values[f.name] ?? ''}
                onChange={(value: string) => setValues((v) => ({ ...v, [f.name]: value }))}
                isInvalid={missing.includes(f.name)}
                isRequired={f.required}
              />
            )
          )}
          <div>
            <Button type="submit" variant="primary" size="sm">
              {t('chat:INPUT.SEND', { defaultValue: 'Send answer' })}
            </Button>
          </div>
        </form>
      )}
    </Surface>
  );
}
