/**
 * DeleteConnectorDialog — the safeguarded connector delete.
 *
 * Drives the backend's two-phase delete contract: the API only soft-deletes
 * when the body carries `confirm: true` plus an asset-disposition `mode`.
 * The dialog makes the operator (1) pick the disposition, (2) see the
 * per-mode consequence + the source-objects-untouched invariant, and
 * (3) type the connector name to arm the delete button.
 *
 * A connector whose worker sweeps its own state first (a type declaring `cleanup`) answers
 * 409 `CLEANUP_IN_PROGRESS` until it has. That is progress, not a failure: the dialog says
 * it is cleaning up and sends the same delete again every few seconds, until it succeeds,
 * answers anything else, or ten minutes pass.
 */

import { useEffect, useRef, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { Link } from '@tanstack/react-router';
import { usePermission } from '@/authorization';
import {
  CLEANUP_GIVE_UP_MS,
  CLEANUP_RETRY_MS,
  isCleanupFailure,
  isCleanupInProgress,
  isForbidden,
  parseForcedDelete,
  targetedBy,
  type ForcedDeleteOutcome,
} from '../model/targeted';
import { deleteSourceNoteKey } from '../model/typePages';
import {
  useConnectors,
  useDeleteConnector,
  useRefreshConnector,
  type ConnectorDeletionMode,
} from '../api';
import type { Connector } from '../types';

interface DeleteConnectorDialogProps {
  connector: Connector | null;
  isOpen: boolean;
  onClose: () => void;
  /** Called after a confirmed, successful delete (e.g. navigate off detail). */
  onDeleted?: () => void;
}

const MODES: ConnectorDeletionMode[] = ['keep_assets', 'orphan_assets', 'archive_assets'];

/** Which connectors copy into this one, by name, each opening its own page. */
function TargetedNotice({ connectorIds }: { connectorIds: string[] }) {
  const { t } = useI18n('settings');
  const { data } = useConnectors();
  const names = new Map((data ?? []).map((c) => [c.connectorId, c.name]));
  return (
    <div
      role="alert"
      className="mt-4 rounded-lg border border-danger/40 bg-danger/10 p-3"
      data-testid="connector-delete-targeted"
    >
      <p className="text-sm font-medium text-danger">{t('CONNECTORS.DELETE_DIALOG.TARGETED')}</p>
      <p className="mt-1 text-xs text-text-secondary">
        {t('CONNECTORS.DELETE_DIALOG.TARGETED_HINT')}
      </p>
      <ul className="mt-2 space-y-0.5 text-sm">
        {connectorIds.map((id) => (
          <li key={id}>
            <Link
              to="/settings/connectors/$connectorId"
              params={{ connectorId: id }}
              className="text-primary hover:underline"
            >
              {names.get(id) ?? id}
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function DeleteConnectorDialog({
  connector,
  isOpen,
  onClose,
  onDeleted,
}: DeleteConnectorDialogProps) {
  const { t } = useI18n('settings');
  const [mode, setMode] = useState<ConnectorDeletionMode>('keep_assets');
  const [nameConfirmation, setNameConfirmation] = useState('');
  const [targeted, setTargeted] = useState<string[] | null>(null);
  // While the connector's worker cleans up: the delete is sent again on a timer.
  const [cleaningState, setCleaning] = useState(false);
  const [cleanupTimedOut, setCleanupTimedOut] = useState(false);
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The worker's own clean-up failed: who holds `connectors:manage` may delete anyway.
  const [cleanupFailed, setCleanupFailed] = useState(false);
  const [confirmingForce, setConfirmingForce] = useState(false);
  const [forceForbidden, setForceForbidden] = useState(false);
  const [forced, setForced] = useState<ForcedDeleteOutcome | null>(null);
  const deleteConnector = useDeleteConnector();
  const refreshConnector = useRefreshConnector();
  const { can } = usePermission();
  const canForce = can('manage', 'Connector');

  const stopRetrying = () => {
    if (retryTimer.current) clearTimeout(retryTimer.current);
    retryTimer.current = null;
  };
  // Closing the dialog, or leaving the page, stops sending it (the worker's cleanup
  // carries on server-side).
  useEffect(() => {
    if (!isOpen) stopRetrying();
  }, [isOpen]);
  useEffect(() => stopRetrying, []);
  const cleaning = cleaningState && isOpen;

  if (!connector) return null;

  const nameMatches = nameConfirmation.trim() === connector.name;
  const busy = deleteConnector.isPending || cleaning;

  const send = (
    input: { connectorId: string; mode: ConnectorDeletionMode; force?: boolean },
    giveUpAt: number
  ) => {
    deleteConnector.mutate(input, {
      onSuccess: (data) => {
        setCleaning(false);
        toast.success(t('CONNECTORS.TOAST.DELETE_SUCCESS'));
        if (input.force) {
          // Stay open: the operator reads what may remain before the page is left.
          setConfirmingForce(false);
          setForced(parseForcedDelete(data));
          return;
        }
        onClose();
        onDeleted?.();
      },
      onError: (error) => {
        if (isCleanupInProgress(error)) {
          if (Date.now() >= giveUpAt) {
            setCleaning(false);
            setCleanupTimedOut(true);
            return;
          }
          setCleaning(true);
          retryTimer.current = setTimeout(() => send(input, giveUpAt), CLEANUP_RETRY_MS);
          return;
        }
        setCleaning(false);
        if (input.force && isForbidden(error)) {
          setConfirmingForce(false);
          setForceForbidden(true);
          return;
        }
        if (!input.force && isCleanupFailure(error)) {
          setCleanupFailed(true);
          return;
        }
        // Other connectors copy into this one: say which, instead of a bare failure.
        const copiers = targetedBy(error);
        if (copiers) setTargeted(copiers);
        else toast.error(t('CONNECTORS.TOAST.DELETE_FAILED'));
      },
    });
  };

  // Closing stops sending the delete; the worker's cleanup carries on server-side.
  const handleClose = () => {
    stopRetrying();
    setCleaning(false);
    onClose();
  };

  // Leaving the result of a forced delete: the connector is gone, so leave its page.
  const handleForcedDone = () => {
    void refreshConnector(connector.connectorId);
    onClose();
    onDeleted?.();
  };

  const handleForce = () => {
    setForceForbidden(false);
    send({ connectorId: connector.connectorId, mode, force: true }, Date.now());
  };

  const handleConfirm = () => {
    stopRetrying();
    setTargeted(null);
    setCleanupTimedOut(false);
    setCleanupFailed(false);
    setConfirmingForce(false);
    setForceForbidden(false);
    send({ connectorId: connector.connectorId, mode }, Date.now() + CLEANUP_GIVE_UP_MS);
  };

  if (forced) {
    return (
      <Dialog
        isOpen={isOpen}
        onClose={handleForcedDone}
        size="md"
        aria-label={t('CONNECTORS.DELETE_DIALOG.FORCE_DONE_TITLE')}
      >
        <h2 className="text-lg font-semibold text-text mb-2">
          {t('CONNECTORS.DELETE_DIALOG.FORCE_DONE_TITLE')}
        </h2>
        <div className="space-y-3" data-testid="connector-delete-forced-result">
          {forced.mayRemain.length > 0 ? (
            <>
              <p className="text-sm text-text-secondary">
                {t('CONNECTORS.DELETE_DIALOG.FORCE_MAY_REMAIN')}
              </p>
              <ul className="list-disc space-y-1 pl-5 text-sm text-text">
                {forced.mayRemain.map((entry) => (
                  <li key={entry.kind} data-testid={`connector-delete-remain-${entry.kind}`}>
                    {t(`CONNECTORS.DELETE_DIALOG.MAY_REMAIN.${entry.kind.toUpperCase()}`, {
                      defaultValue: entry.message,
                    })}
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="text-sm text-text-secondary">
              {t('CONNECTORS.DELETE_DIALOG.FORCE_NOTHING_REMAINS')}
            </p>
          )}
          {forced.rowsPending && (
            <p className="text-sm text-text-secondary" data-testid="connector-delete-rows-pending">
              {t('CONNECTORS.DELETE_DIALOG.FORCE_ROWS_PENDING')}
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2 mt-6">
          <Button onPress={handleForcedDone} data-testid="connector-delete-forced-close">
            {t('common:ACTIONS.CLOSE')}
          </Button>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={handleClose}
      size="md"
      aria-label={t('CONNECTORS.DELETE_DIALOG.TITLE')}
    >
      <h2 className="text-lg font-semibold text-text mb-2">
        {t('CONNECTORS.DELETE_DIALOG.TITLE')}
      </h2>
      <p className="text-sm text-text-secondary mb-4">
        {t('CONNECTORS.DELETE_DIALOG.DESCRIPTION', {
          name: connector.name,
          count: connector.objectCount ?? 0,
        })}
      </p>

      <div className="space-y-4">
        <div className="space-y-2">
          <Label className="text-sm font-medium text-text">
            {t('CONNECTORS.DELETE_DIALOG.DISPOSITION_LABEL')}
          </Label>
          <Select
            items={MODES.map((m) => ({
              id: m,
              name: t(`CONNECTORS.DELETE_DIALOG.MODE_${m.toUpperCase()}`),
            }))}
            selectedKey={mode}
            onSelectionChange={(k) => setMode(k as ConnectorDeletionMode)}
            aria-label={t('CONNECTORS.DELETE_DIALOG.DISPOSITION_LABEL')}
            data-testid="connector-delete-disposition"
          >
            {(item: { id: string; name: string }) => (
              <SelectItem id={item.id}>{item.name}</SelectItem>
            )}
          </Select>
        </div>

        {/* Per-mode consequence + the invariant that source S3 objects are never touched. */}
        <div className="p-3 rounded-lg bg-status-warning-bg border border-status-warning-bg/50">
          <p className="text-sm text-text">
            {t(`CONNECTORS.DELETE_DIALOG.WARNING_${mode.toUpperCase()}`)}
          </p>
          <p className="text-xs text-text-secondary mt-1">
            {t(deleteSourceNoteKey(connector.connectorType))}
          </p>
        </div>

        <div>
          <Label className="text-sm font-medium text-text" htmlFor="delete-connector-name">
            {t('CONNECTORS.DELETE_DIALOG.TYPE_TO_CONFIRM', { name: connector.name })}
          </Label>
          <Input
            id="delete-connector-name"
            value={nameConfirmation}
            onChange={setNameConfirmation}
            placeholder={connector.name}
            className="mt-1 w-full"
            aria-label={t('CONNECTORS.DELETE_DIALOG.TYPE_TO_CONFIRM', { name: connector.name })}
          />
        </div>
      </div>

      {targeted && <TargetedNotice connectorIds={targeted} />}
      {cleaning && (
        <p
          role="status"
          className="mt-4 flex items-center gap-2 text-sm text-text-secondary"
          data-testid="connector-delete-cleaning"
        >
          <Spinner size="sm" />
          {t('CONNECTORS.DELETE_DIALOG.CLEANING_UP')}
        </p>
      )}
      {cleanupTimedOut && (
        <p
          role="alert"
          className="mt-4 rounded-lg border border-danger/40 bg-danger/10 p-3 text-sm text-danger"
          data-testid="connector-delete-cleanup-timeout"
        >
          {t('CONNECTORS.DELETE_DIALOG.CLEANUP_TIMEOUT')}
        </p>
      )}

      {cleanupFailed && (
        <div
          role="alert"
          className="mt-4 space-y-2 rounded-lg border border-danger/40 bg-danger/10 p-3"
          data-testid="connector-delete-cleanup-failed"
        >
          <p className="text-sm font-medium text-danger">
            {t('CONNECTORS.DELETE_DIALOG.CLEANUP_FAILED')}
          </p>
          <p className="text-xs text-text-secondary">
            {t(
              canForce
                ? 'CONNECTORS.DELETE_DIALOG.CLEANUP_FAILED_HINT_ADMIN'
                : 'CONNECTORS.DELETE_DIALOG.CLEANUP_FAILED_HINT'
            )}
          </p>
          {canForce && !confirmingForce && (
            <Button
              size="sm"
              variant="danger"
              onPress={() => setConfirmingForce(true)}
              isDisabled={busy}
              data-testid="connector-delete-anyway"
            >
              {t('CONNECTORS.DELETE_DIALOG.DELETE_ANYWAY')}
            </Button>
          )}
        </div>
      )}
      {cleanupFailed && canForce && confirmingForce && (
        <div
          role="alertdialog"
          className="mt-3 space-y-2 rounded-lg border border-danger/40 bg-danger/10 p-3"
          data-testid="connector-delete-force-confirm"
        >
          <p className="text-sm font-medium text-text">
            {t('CONNECTORS.DELETE_DIALOG.FORCE_TITLE')}
          </p>
          <p className="text-xs text-text-secondary">{t('CONNECTORS.DELETE_DIALOG.FORCE_BODY')}</p>
          <div className="flex justify-end gap-2">
            <Button
              size="sm"
              variant="ghost"
              onPress={() => setConfirmingForce(false)}
              isDisabled={deleteConnector.isPending}
            >
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              size="sm"
              variant="danger"
              onPress={handleForce}
              isDisabled={deleteConnector.isPending}
              data-testid="connector-delete-force-confirm-btn"
            >
              {t('CONNECTORS.DELETE_DIALOG.FORCE_CONFIRM')}
            </Button>
          </div>
        </div>
      )}
      {forceForbidden && (
        <p
          role="alert"
          className="mt-4 rounded-lg border border-danger/40 bg-danger/10 p-3 text-sm text-danger"
          data-testid="connector-delete-force-forbidden"
        >
          {t('CONNECTORS.DELETE_DIALOG.FORCE_FORBIDDEN')}
        </p>
      )}

      <div className="flex justify-end gap-2 mt-6">
        <Button
          variant="ghost"
          onPress={handleClose}
          isDisabled={deleteConnector.isPending && !cleaning}
        >
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="danger"
          onPress={handleConfirm}
          isDisabled={!nameMatches || busy}
          data-testid="confirm-delete-connector"
        >
          {cleaning
            ? t('CONNECTORS.DELETE_DIALOG.CLEANING_UP')
            : deleteConnector.isPending
              ? t('common:LOADING.ACTION')
              : t('CONNECTORS.DELETE_DIALOG.CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
