/**
 * The one place a rollback can be executed from.
 *
 * **The page offers, the dialog executes.** The solid danger button exists only in here:
 * a destructive action reachable from a single click on a page a user is
 * scanning is a different product from one that requires a deliberate second step, and
 * the difference is a tenant's pipelines.
 *
 * Three rules beyond that, all of them things a confirmation gets wrong by being polite:
 *
 * 1. **It lists every resource that will be deleted**, from the server's own
 *    `rollbackCandidates` — the same predicate the rollback machine will run. A count
 *    ("3 resources") is not a blast radius; the *names* are, because the user is the only
 *    one who knows whether `app` is the pipeline they care about.
 * 2. **It discloses the three surprises before the fact**: modified resources are
 *    retained, refusals are reported, and the job is terminal afterwards. Each of those is
 *    something a user would otherwise discover from the report, and "we told you
 *    afterwards" is not consent.
 * 3. **Focus rests on cancel, not on the destructive action.** A dialog that opens with
 *    Delete focused turns a stray Enter into a deletion, and Escape cancels rather than
 *    doing nothing — the safe exit is the reflexive one.
 */
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { Button, Dialog } from '@/shared/components/ui/primitives';

export interface RollbackConfirmDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  /** Exactly what the server says it will delete. */
  candidates: string[];
  isPending?: boolean;
}

export function RollbackConfirmDialog({
  isOpen,
  onClose,
  onConfirm,
  candidates,
  isPending = false,
}: RollbackConfirmDialogProps) {
  const { t } = useI18n();

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <div className="flex flex-col gap-4">
        <header className="flex flex-col gap-1">
          <h2 className="text-text text-base font-semibold">{t('templates:ROLLBACK.TITLE')}</h2>
          <p className="text-text-secondary text-sm">{t('templates:ROLLBACK.INTRO')}</p>
        </header>

        <section className="flex flex-col gap-2">
          <h3 className="text-text-secondary text-[11px] font-semibold tracking-wide uppercase">
            {t('templates:ROLLBACK.WILL_DELETE', { amount: candidates.length })}
          </h3>
          {candidates.length === 0 ? (
            // Should not be reachable — the server does not offer the action with nothing
            // to remove — but a dialog that rendered an empty list as "everything" would
            // be the worst possible failure of a confirmation.
            <p className="text-text-secondary text-sm">{t('templates:ROLLBACK.NOTHING')}</p>
          ) : (
            <ul className={`${surfaceClasses('raised')} flex flex-col gap-1 p-3`}>
              {candidates.map((logicalId) => (
                <li key={logicalId} className="text-text font-mono text-xs">
                  {logicalId}
                </li>
              ))}
            </ul>
          )}
        </section>

        {/*
          The three disclosures. A list rather than prose, because each one is a separate
          fact a user may already know or may not, and prose makes skipping all three as
          easy as skipping one.
        */}
        <ul className="text-text-secondary flex list-disc flex-col gap-1 pl-5 text-sm">
          <li>{t('templates:ROLLBACK.RETAINS_MODIFIED')}</li>
          <li>{t('templates:ROLLBACK.REPORTS_REFUSALS')}</li>
          <li>{t('templates:ROLLBACK.TERMINAL_AFTERWARDS')}</li>
        </ul>

        <footer className="flex justify-end gap-2">
          {/*
            `autoFocus` on **cancel**. RAC would otherwise focus the first tabbable
            element, and the first thing in reading order is not the thing a stray Enter
            should trigger.
          */}
          <Button autoFocus size="sm" variant="secondary" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          {/* The only solid danger button in the feature. */}
          <Button
            size="sm"
            variant="danger"
            isDisabled={isPending || candidates.length === 0}
            onPress={onConfirm}
          >
            {t('templates:ROLLBACK.CONFIRM')}
          </Button>
        </footer>
      </div>
    </Dialog>
  );
}
