import { useI18n } from '../contexts/I18nContext';

export default function SubtitleContentSelect({ value, onChange, disabled = false, allowOriginal = false }) {
  const { t } = useI18n();
  return (
    <label className="block">
      <span className="app-field-label">{t('subtitleContent')}</span>
      <select className="app-input w-full" value={value} onChange={event => onChange(event.target.value)} disabled={disabled}>
        {allowOriginal && <option value="original">{t('originalOnly')}</option>}
        <option value="translated">{t('translationOnly')}</option>
        <option value="bilingual">{t('sourceAndTranslation')}</option>
      </select>
    </label>
  );
}
