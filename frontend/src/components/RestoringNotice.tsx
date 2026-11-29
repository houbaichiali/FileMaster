import { useTranslation } from 'react-i18next'
import { ProcessingIndicator } from './ProcessingIndicator'

/** Shown for a moment while the file kept in the session is fetched again after a page reload. */
export function RestoringNotice() {
  const { t } = useTranslation()
  return <ProcessingIndicator label={t('common.loading')} />
}
