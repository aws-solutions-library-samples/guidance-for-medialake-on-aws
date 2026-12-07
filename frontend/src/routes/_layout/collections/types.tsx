import { createFileRoute } from '@tanstack/react-router';
import { useI18n } from '@/i18n';

export const Route = createFileRoute('/_layout/collections/types')({
  component: RouteComponent,
});

function RouteComponent() {
  const { t } = useI18n('common');
  return <div>{t('PAGES.COMING_SOON')}</div>;
}
