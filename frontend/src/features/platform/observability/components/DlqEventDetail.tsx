/**
 * DlqEventDetail — one failed message, including its original payload.
 *
 * **This is a data-exposure surface, not just a read.** The payload is raw customer
 * event data, which is why the detail endpoint is gated behind the observability
 * scope and treated as equivalent to the Neptune console. It is also why the payload
 * is only fetched when a specific item is opened, rather than being carried on the
 * list responses.
 *
 * Replay-with-edit is the high-value action here. A batch that failed on one bad
 * field usually needs the same correction applied across it, and the alternative to
 * editing in place is discarding the work and hoping it can be regenerated upstream.
 *
 * **Availability comes from the server's refusal fields, not from inference.** The API
 * returns `replayRefusal` / `discardRefusal` on every item — `null` when the action is
 * available, otherwise the reason — precisely so this component can disable a button
 * and say why instead of offering one that will fail. An earlier version instead gated
 * replay on `replayTargetUrl`, a field the API deliberately never returns because a
 * queue URL is internal routing detail. The field was therefore always `undefined`, so
 * the button was disabled on every message including replayable ones, and the "nothing
 * to replay to" notice showed unconditionally. It type-checked because the field was
 * declared optional. Read the refusal; never re-derive it.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { Badge, Button, Dialog, Spinner, TextArea, toast } from '@/shared/components/ui/primitives';
import { formatDateTime, formatNumber } from '@/shared/utils/format';
import {
  useDiscardDlqEvent,
  useDlqEvent,
  useReplayDlqEvent,
  useReplayModifiedDlqEvent,
} from '../api';
import { PLATFORM_TENANT_SCOPE, type DlqEvent } from '../types';
import {
  domainLabel,
  errorCodeLabel,
  severityLabel,
  statusLabel,
  tenantLabel,
} from '../utils/labels';

/**
 * Minimum discard reason length, matching `DiscardRequest.reason` server-side.
 *
 * Kept in step deliberately: the client previously accepted any non-blank string, so a
 * one-character reason passed the disabled check and then 422'd — the operator saw a
 * generic failure for a field they had filled in.
 */
const MIN_DISCARD_REASON = 3;

export interface DlqEventDetailProps {
  eventId: string | null;
  onClose: () => void;
}

export function DlqEventDetail({ eventId, onClose }: DlqEventDetailProps) {
  const { t } = useI18n('settings');
  const { data, isLoading, isError } = useDlqEvent(eventId);

  return (
    <Dialog
      isOpen={eventId !== null}
      onClose={onClose}
      size="xl"
      aria-label={t('PLATFORM_OBSERVABILITY.INBOX.DETAIL_TITLE')}
    >
      <h2 className="text-base font-medium text-text">
        {t('PLATFORM_OBSERVABILITY.INBOX.DETAIL_TITLE')}
      </h2>

      {isLoading ? (
        <div className="flex justify-center py-8">
          <Spinner size="sm" />
        </div>
      ) : isError || !data ? (
        <p className="py-8 text-center text-sm text-danger">
          {t('PLATFORM_OBSERVABILITY.INBOX.LOAD_FAILED')}
        </p>
      ) : (
        <div className="mt-3 space-y-4">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm md:grid-cols-3">
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_DOMAIN')}
              value={domainLabel(t, data.domain)}
              title={data.domain}
            />
            {/* The friendly name leads and the code is the tooltip: an operator scans
                the sentence but pastes the code into a search. */}
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_ERROR_CODE')}
              value={errorCodeLabel(t, data.errorCode)}
              title={data.errorCode}
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_QUEUE')}
              value={data.queueName}
              mono
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_TENANT')}
              value={tenantLabel(t, data.tenantId, PLATFORM_TENANT_SCOPE)}
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_SEVERITY')}
              value={severityLabel(t, data.severity)}
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_FAILURE_CLASS')}
              value={data.failureClass}
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_RETRYABILITY')}
              value={data.retryability}
            />
            <Field label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_DLQ_KIND')} value={data.dlqKind} />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_ATTEMPTS')}
              value={formatNumber(data.attemptCount)}
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_FIRST_SEEN')}
              value={formatDateTime(data.firstSeenAt)}
            />
            <Field
              label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_LAST_SEEN')}
              value={formatDateTime(data.lastSeenAt)}
            />
            <div>
              <dt className="text-xs text-text-secondary">
                {t('PLATFORM_OBSERVABILITY.INBOX.FIELD_STATUS')}
              </dt>
              <dd className="mt-0.5">
                <Badge variant="default">{statusLabel(t, data.status)}</Badge>
              </dd>
            </div>
            {data.discardReason && (
              <Field
                label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_DISCARD_REASON')}
                value={data.discardReason}
              />
            )}
            {data.resolvedAt && (
              <Field
                label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_RESOLVED_AT')}
                value={formatDateTime(data.resolvedAt)}
              />
            )}
            {data.resolvedBy && (
              <Field
                label={t('PLATFORM_OBSERVABILITY.INBOX.FIELD_RESOLVED_BY')}
                value={data.resolvedBy}
              />
            )}
          </dl>

          <AttemptHistory event={data} />

          {/* Truncation changes what replay *means* — it would send a partial message —
              so it is stated next to the payload rather than left implicit. */}
          {data.payloadTruncated && (
            <p className="rounded-md bg-status-warning-bg px-3 py-2 text-xs text-status-warning-text">
              {t('PLATFORM_OBSERVABILITY.INBOX.PAYLOAD_TRUNCATED')}
            </p>
          )}

          {/* Keyed by event id so opening a different message remounts the editor.
              That makes "a new message means a fresh, unedited body" a structural
              guarantee rather than something an effect has to remember to do — and
              the failure mode it rules out is replaying one message's edit onto
              another, which is not a bug anyone would notice from the UI. */}
          <EventActions key={data.eventId} event={data} onClose={onClose} />
        </div>
      )}

      <div className="mt-4 flex justify-end">
        <Button variant="ghost" onPress={onClose}>
          {t('PLATFORM_OBSERVABILITY.INBOX.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}

/**
 * Every recorded delivery of this failure, newest last.
 *
 * The API has always returned this and nothing rendered it, so an operator could see
 * `attemptCount: 7` with no way to learn whether those seven were the same error or a
 * drift across three. The whole point of converging redeliveries onto one item is that
 * the history survives; showing it is what makes that worth doing.
 */
function AttemptHistory({ event }: { event: DlqEvent }) {
  const { t } = useI18n('settings');
  const history = event.retryHistory ?? [];

  return (
    <section>
      <h3 className="text-xs font-medium text-text-secondary">
        {t('PLATFORM_OBSERVABILITY.INBOX.HISTORY')}
      </h3>
      {history.length === 0 ? (
        <p className="mt-1 text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.INBOX.HISTORY_EMPTY')}
        </p>
      ) : (
        <ol className="mt-1 space-y-0.5 text-xs text-text-secondary">
          {history.map((attempt, index) => (
            <li key={`${attempt.at}-${index}`} className="flex flex-wrap gap-2">
              <span className="tabular-nums">{formatDateTime(attempt.at)}</span>
              <span title={attempt.errorCode}>{errorCodeLabel(t, attempt.errorCode)}</span>
              <span>{attempt.retryability}</span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

/**
 * The payload editor and the two actions.
 *
 * Split out and keyed by event id so its state initialises at mount from the message
 * being opened. See the call site.
 */
function EventActions({ event, onClose }: { event: DlqEvent; onClose: () => void }) {
  const { t } = useI18n('settings');
  const original = event.originalMessage ?? '';
  const [body, setBody] = useState(original);
  const [reason, setReason] = useState('');

  const replay = useReplayDlqEvent();
  const replayModified = useReplayModifiedDlqEvent();
  const discard = useDiscardDlqEvent();

  const busy = replay.isPending || replayModified.isPending || discard.isPending;

  // Derived from the body rather than latched on first keystroke. The previous flag
  // was set on change and never cleared, so typing one character and deleting it left
  // the primary action permanently on "Replay with edits" — posting to a different
  // endpoint and writing a different audit record for a byte-identical payload.
  const edited = body !== original;
  const bodyIsValidJson = isParseableJson(body);
  const replayBlocked = event.replayRefusal !== null;
  const discardBlocked = event.discardRefusal !== null;
  const reasonTooShort = reason.trim().length < MIN_DISCARD_REASON;

  const done = (message: string) => {
    toast.success(message);
    onClose();
  };
  const fail = () => toast.error(t('PLATFORM_OBSERVABILITY.INBOX.ACTION_FAILED'));

  return (
    <>
      <div>
        {/* `textAreaClassName`, not `className`: the latter styles the field
            wrapper, which restyled the label and dropped the non-inherited half of
            what was passed. The editor keeps the primitive's text size — only the
            monospace face is payload-specific. */}
        <TextArea
          label={t('PLATFORM_OBSERVABILITY.INBOX.PAYLOAD')}
          value={body}
          onChange={setBody}
          rows={10}
          textAreaClassName="font-mono"
        />
        <div className="mt-1 flex flex-wrap items-center gap-3">
          {edited && (
            <p className="text-xs text-status-warning-text">
              {t('PLATFORM_OBSERVABILITY.INBOX.EDITED_NOTE')}
            </p>
          )}
          {/* Validated here rather than left to the server: an invalid body is a typo
              the operator can see and fix, and a 400 arriving after the fact reads as
              the platform refusing a correct action. */}
          {edited && !bodyIsValidJson && (
            <p className="text-xs text-danger">
              {t('PLATFORM_OBSERVABILITY.INBOX.PAYLOAD_INVALID')}
            </p>
          )}
          {edited && (
            <Button size="sm" variant="ghost" onPress={() => setBody(original)}>
              {t('PLATFORM_OBSERVABILITY.INBOX.PAYLOAD_RESET')}
            </Button>
          )}
        </div>
      </div>

      <div className="mt-4 space-y-2">
        {/* The server's own words for why an action is unavailable, rather than a
            guess reconstructed from other fields. */}
        {replayBlocked && (
          <p className="rounded-md bg-status-neutral-bg px-3 py-2 text-xs text-status-neutral-text">
            {t('PLATFORM_OBSERVABILITY.INBOX.REPLAY_REFUSED', { reason: event.replayRefusal })}
          </p>
        )}
        {discardBlocked && (
          <p className="rounded-md bg-status-neutral-bg px-3 py-2 text-xs text-status-neutral-text">
            {t('PLATFORM_OBSERVABILITY.INBOX.DISCARD_REFUSED', { reason: event.discardRefusal })}
          </p>
        )}

        <div className="flex flex-wrap items-end gap-2">
          <PermissionGate action="replay" subject="PlatformObservability">
            <Button
              variant="primary"
              isDisabled={busy || replayBlocked || (edited && !bodyIsValidJson)}
              onPress={() =>
                edited
                  ? replayModified.mutate(
                      { eventId: event.eventId, body },
                      {
                        onSuccess: () => done(t('PLATFORM_OBSERVABILITY.INBOX.REPLAYED_MODIFIED')),
                        onError: fail,
                      }
                    )
                  : replay.mutate(
                      { eventId: event.eventId },
                      {
                        onSuccess: () => done(t('PLATFORM_OBSERVABILITY.INBOX.REPLAYED')),
                        onError: fail,
                      }
                    )
              }
            >
              {edited
                ? t('PLATFORM_OBSERVABILITY.INBOX.REPLAY_MODIFIED')
                : t('PLATFORM_OBSERVABILITY.INBOX.REPLAY')}
            </Button>
          </PermissionGate>

          <PermissionGate action="discard" subject="PlatformObservability">
            <div className="flex flex-1 items-end gap-2">
              <div className="flex-1">
                <TextArea
                  label={t('PLATFORM_OBSERVABILITY.INBOX.DISCARD_REASON')}
                  value={reason}
                  onChange={setReason}
                  rows={1}
                  isRequired
                  isInvalid={reason.length > 0 && reasonTooShort}
                />
                {/* Announced, not just painted: the danger button being inert needs a
                    stated reason or assistive tech users are left guessing. */}
                {reason.length > 0 && reasonTooShort && (
                  <p role="alert" className="mt-1 text-xs text-danger">
                    {t('PLATFORM_OBSERVABILITY.INBOX.REASON_TOO_SHORT', {
                      min: MIN_DISCARD_REASON,
                    })}
                  </p>
                )}
              </div>
              <Button
                variant="danger"
                isDisabled={busy || discardBlocked || reasonTooShort}
                onPress={() =>
                  discard.mutate(
                    { eventId: event.eventId, reason },
                    {
                      onSuccess: () => done(t('PLATFORM_OBSERVABILITY.INBOX.DISCARDED')),
                      onError: fail,
                    }
                  )
                }
              >
                {t('PLATFORM_OBSERVABILITY.INBOX.DISCARD')}
              </Button>
            </div>
          </PermissionGate>
        </div>
      </div>
    </>
  );
}

/** Whether a string is JSON the replay endpoint will accept. */
function isParseableJson(value: string): boolean {
  if (value.trim().length === 0) return false;
  try {
    JSON.parse(value);
    return true;
  } catch {
    return false;
  }
}

function Field({
  label,
  value,
  mono,
  title,
}: {
  label: string;
  value: string;
  mono?: boolean;
  title?: string;
}) {
  return (
    <div>
      <dt className="text-xs text-text-secondary">{label}</dt>
      <dd
        className={`mt-0.5 truncate text-text ${mono ? 'font-mono text-xs' : ''}`}
        title={title ?? value}
      >
        {value || '—'}
      </dd>
    </div>
  );
}
