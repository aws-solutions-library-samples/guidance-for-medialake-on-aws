import { createFileRoute } from '@tanstack/react-router';
import { useI18n } from '@/i18n';

export const Route = createFileRoute('/_layout/settings/branding')({
  component: RouteComponent,
});

function RouteComponent() {
  const { t } = useI18n('settings');
  return <div>{t('BRANDING.TITLE')}</div>;
}
