/**
 * WelcomeModal — the one-time welcome, shown on a user's first visit to a tenant.
 *
 * It offers choices rather than starting anything: take the basics tour, set the
 * workspace up (admins), explore with sample data, read the guide, or skip. Every
 * choice records that the welcome was answered, so it does not come back; all of
 * them stay reachable from Help afterwards.
 */

import { useNavigate } from '@tanstack/react-router';
import { BookOpen, ClipboardList, Compass, Sparkles } from 'lucide-react';
import type { ReactNode } from 'react';
import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import { SampleDataControl } from '../checklists/SampleDataControl';

export interface WelcomeModalProps {
  isAdmin: boolean;
  onStartTour: () => void;
  onSetUp: () => void;
  /** Any close: skip, Esc, outside click, or after following a link. */
  onClose: () => void;
}

function Choice({
  icon,
  title,
  desc,
  action,
}: {
  icon: ReactNode;
  title: string;
  desc: string;
  action: ReactNode;
}) {
  return (
    <li className="flex items-start gap-3 rounded-lg border border-border p-3">
      <span className="mt-0.5 shrink-0 text-primary" aria-hidden="true">
        {icon}
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium text-text">{title}</p>
        <p className="text-sm text-text-secondary">{desc}</p>
      </div>
      <div className="shrink-0 self-center">{action}</div>
    </li>
  );
}

export function WelcomeModal({ isAdmin, onStartTour, onSetUp, onClose }: WelcomeModalProps) {
  const { t } = useI18n('onboarding');
  const navigate = useNavigate();

  return (
    <Dialog isOpen onClose={onClose} size="lg" aria-labelledby="welcome-title">
      <div className="space-y-5">
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-full bg-primary/15 text-primary">
            <Sparkles className="h-5 w-5" aria-hidden="true" />
          </span>
          <div>
            <h2 id="welcome-title" className="text-lg font-semibold text-text">
              {t('WELCOME.TITLE')}
            </h2>
            <p className="text-sm text-text-secondary">
              {isAdmin ? t('WELCOME.DESC_ADMIN') : t('WELCOME.DESC')}
            </p>
          </div>
        </div>

        <ul className="space-y-2">
          <Choice
            icon={<Compass className="h-5 w-5" />}
            title={t('WELCOME.TOUR_TITLE')}
            desc={t('WELCOME.TOUR_DESC')}
            action={
              <Button variant="primary" size="sm" onPress={onStartTour}>
                {t('ACTIONS.START_TOUR')}
              </Button>
            }
          />
          {isAdmin && (
            <Choice
              icon={<ClipboardList className="h-5 w-5" />}
              title={t('WELCOME.SETUP_TITLE')}
              desc={t('WELCOME.SETUP_DESC')}
              action={
                <Button variant="secondary" size="sm" onPress={onSetUp}>
                  {t('WELCOME.SETUP_ACTION')}
                </Button>
              }
            />
          )}
          <Choice
            icon={<Sparkles className="h-5 w-5" />}
            title={t('WELCOME.SAMPLE_TITLE')}
            desc={t('WELCOME.SAMPLE_DESC')}
            action={<SampleDataControl compact />}
          />
          <Choice
            icon={<BookOpen className="h-5 w-5" />}
            title={t('WELCOME.GUIDE_TITLE')}
            desc={t('WELCOME.GUIDE_DESC')}
            action={
              <Button
                variant="ghost"
                size="sm"
                onPress={() => {
                  onClose();
                  void navigate({ to: '/help' as '/' });
                }}
              >
                {t('ACTIONS.OPEN_GUIDE')}
              </Button>
            }
          />
        </ul>

        <div className="flex items-center justify-between gap-2 pt-1">
          <p className="text-xs text-text-secondary">{t('WELCOME.LATER_HINT')}</p>
          <Button variant="ghost" size="sm" onPress={onClose}>
            {t('ACTIONS.SKIP')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
