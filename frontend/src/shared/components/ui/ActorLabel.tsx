/**
 * Who did something, rendered as a person where possible and as an identifier otherwise.
 *
 * Three surfaces were printing a raw Cognito `sub` in a column of otherwise readable
 * cells — the imports history's "By", the schema registry's "Creator", a prompt's
 * "Owner" — and on a fresh tenant the first row of the imports list read
 * `system-installer`, an internal string, because deploy-time provisioning wrote it.
 *
 * What this deliberately does **not** do is query the users directory itself.
 * `GET /users` is gated on `users:list`, which an Editor does not have, so an
 * unconditional read would trade an opaque id for an *empty* one on exactly the
 * accounts that read these lists most. A caller already using the permission-safe
 * shared resolver may provide `resolvedLabel`; otherwise arbitrary people retain
 * their mono id. The signed-in user and known system actors remain free to name.
 */
import { useI18n } from '@/i18n';
import { useAuthSession } from '@/features/auth/store/authStore';

/**
 * Actor ids the platform writes for itself rather than for a person.
 *
 * `system-installer` is what deploy-time template hydration records
 * (`templates/api/routes/hydration.py`). A cross-boundary literal, so it is named here
 * once rather than compared inline at three call sites.
 */
const SYSTEM_ACTOR_IDS: ReadonlySet<string> = new Set(['system-installer', 'system', 'SYSTEM']);

export interface ActorLabelProps {
  /** The recorded actor — a Cognito `sub`, a system id, or nothing. */
  actorId?: string | null;
  /**
   * The caller already knows this was the platform, not a person. Preferred over
   * matching the id, because a server flag is authoritative and an id match is a guess.
   */
  isSystem?: boolean;
  /**
   * Optional name supplied by a permission-aware directory resolver. This component
   * still owns the higher-priority You/System policy and never performs the gated
   * directory read itself.
   */
  resolvedLabel?: string | null;
  /**
   * What to show for a person who cannot be named, in place of the raw id. The id moves
   * to the tooltip. Omit it where an operator needs the id on screen.
   */
  unresolvedLabel?: string;
  className?: string;
}

export function ActorLabel({
  actorId,
  isSystem = false,
  resolvedLabel,
  unresolvedLabel,
  className,
}: ActorLabelProps) {
  const { t } = useI18n('common');
  const session = useAuthSession();

  if (isSystem || (actorId && SYSTEM_ACTOR_IDS.has(actorId))) {
    return <span className={className}>{t('common:ACTOR.SYSTEM')}</span>;
  }
  if (!actorId) {
    return (
      <>
        <span aria-hidden="true" className={className}>
          —
        </span>
        <span className="sr-only">{t('common:ACTOR.UNKNOWN')}</span>
      </>
    );
  }
  if (session.user?.id && actorId === session.user.id) {
    return <span className={className}>{t('common:ACTOR.YOU')}</span>;
  }
  if (resolvedLabel?.trim() && resolvedLabel !== actorId) {
    return (
      <span className={className} title={actorId}>
        {resolvedLabel}
      </span>
    );
  }
  if (unresolvedLabel) {
    return (
      <span className={className} title={actorId}>
        {unresolvedLabel}
      </span>
    );
  }
  return <span className={`${className ?? ''} font-mono text-xs`.trim()}>{actorId}</span>;
}
