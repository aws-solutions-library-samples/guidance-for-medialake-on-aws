/**
 * ExternalDiagnostics — links that leave Media Lake for the AWS Management Console.
 *
 * Deep links out are genuinely useful: CloudWatch Logs Insights pre-filtered to a
 * domain's log groups and the brushed time range is a far better next step than
 * anything this app is going to reimplement. But an out-link is a boundary, and the
 * whole point of this component is that the boundary is explicit rather than
 * discovered.
 *
 * Four things make that work, and none of them are decoration:
 *
 * 1. **Grouped, not inline.** Every out-link lives in this one labelled section. An
 *    external link mixed into in-product content is ambiguous — the user cannot tell
 *    from the affordance whether they are about to navigate or leave.
 * 2. **Account and region on the header.** Diagnosing the wrong environment is a
 *    real and expensive mistake, and it is silent: the AWS console looks the same in
 *    every account.
 * 3. **A first-use interstitial, persisted per user.** The single most likely wrong
 *    assumption is that a Media Lake session grants AWS access. It does not, and a
 *    link may land on a sign-in page. Saying so once, before the first click, is
 *    cheaper than the confusion.
 * 4. **A standing note that survives dismissal.** The interstitial is shown once;
 *    the boundary is permanent, so the section keeps a quieter version of the same
 *    statement.
 *
 * Every link names its destination in its accessible name — "Open in AWS Console:
 * CloudWatch Logs Insights (opens in a new tab)" — because an icon-only external
 * link tells a screen-reader user neither where it goes nor that it leaves.
 */

import { useCallback, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Surface } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';

/** Persisted per user, so the interstitial is a one-time cost. */
const ACKNOWLEDGED_KEY = 'medialake.observability.awsConsoleAcknowledged';

export interface ExternalTarget {
  /** Stable key, used for the React key and the i18n tool name. */
  id: string;
  /** Human-readable destination, e.g. "CloudWatch Logs Insights". */
  tool: string;
  href: string;
}

export interface ExternalDiagnosticsProps {
  /** AWS account the links point at. Shown so nobody debugs the wrong environment. */
  accountId?: string;
  region?: string;
  targets: ExternalTarget[];
}

function hasAcknowledged(): boolean {
  try {
    return globalThis.localStorage?.getItem(ACKNOWLEDGED_KEY) === 'true';
  } catch {
    // Private-browsing modes throw on localStorage access. Failing closed here
    // means the interstitial shows again, which is the harmless direction.
    return false;
  }
}

function rememberAcknowledged(): void {
  try {
    globalThis.localStorage?.setItem(ACKNOWLEDGED_KEY, 'true');
  } catch (error) {
    logger.debug('[ExternalDiagnostics] Could not persist acknowledgement', { error });
  }
}

export function ExternalDiagnostics({ accountId, region, targets }: ExternalDiagnosticsProps) {
  const { t } = useI18n('settings');
  const [pending, setPending] = useState<ExternalTarget | null>(null);

  const open = useCallback((target: ExternalTarget) => {
    // `noopener` is not optional on a `_blank` link: without it the opened page
    // gets a handle on this window and can navigate it.
    globalThis.open(target.href, '_blank', 'noopener,noreferrer');
  }, []);

  const handlePress = useCallback(
    (target: ExternalTarget) => {
      if (hasAcknowledged()) {
        open(target);
        return;
      }
      setPending(target);
    },
    [open]
  );

  const confirm = useCallback(() => {
    if (!pending) return;
    rememberAcknowledged();
    open(pending);
    setPending(null);
  }, [pending, open]);

  if (targets.length === 0) return null;

  return (
    <Surface variant="card">
      <Surface.Header>
        <h3 className="text-sm font-medium text-text">
          {t('PLATFORM_OBSERVABILITY.EXTERNAL.TITLE')}
        </h3>
        {(accountId || region) && (
          <p className="mt-1 font-mono text-xs text-text-secondary">
            {t('PLATFORM_OBSERVABILITY.EXTERNAL.CONTEXT', {
              account: accountId ?? '—',
              region: region ?? '—',
            })}
          </p>
        )}
        {/* The standing note. The interstitial is dismissed once; the boundary is
            not, so the disclosure has to outlive it. */}
        <p className="mt-2 text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.EXTERNAL.STANDING_NOTE')}
        </p>
      </Surface.Header>

      <Surface.Body>
        <ul className="space-y-1">
          {targets.map((target) => (
            <li key={target.id}>
              <Button
                variant="ghost"
                size="sm"
                className="w-full justify-start"
                onPress={() => handlePress(target)}
                // Names the destination and warns about the new tab, so this is
                // usable without seeing the icon.
                aria-label={t('PLATFORM_OBSERVABILITY.EXTERNAL.OPEN_IN_AWS', {
                  tool: target.tool,
                })}
              >
                <ExternalLink aria-hidden="true" className="mr-2 h-4 w-4 shrink-0" />
                <span className="truncate">{target.tool}</span>
              </Button>
            </li>
          ))}
        </ul>
      </Surface.Body>

      <Dialog
        isOpen={pending !== null}
        onClose={() => setPending(null)}
        aria-label={t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.TITLE')}
      >
        <h2 className="text-base font-medium text-text">
          {t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.TITLE')}
        </h2>
        <div className="mt-3 space-y-3 text-sm text-text-secondary">
          <p>{t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.LEAVING')}</p>
          <p>
            {t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.CREDENTIALS', {
              account: accountId ?? '—',
              region: region ?? '—',
            })}
          </p>
          <p>{t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.NO_PROXY')}</p>
          <p>{t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.READ_ONLY_ADVICE')}</p>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setPending(null)}>
            {t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.CANCEL')}
          </Button>
          <Button variant="primary" onPress={confirm}>
            {t('PLATFORM_OBSERVABILITY.EXTERNAL.INTERSTITIAL.CONTINUE')}
          </Button>
        </div>
      </Dialog>
    </Surface>
  );
}
