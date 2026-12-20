import { useRef, useState } from 'react';
import { useI18n } from '../contexts/I18nContext';
import { documentUrl } from '../utils/independentDocument';

export default function Proofreading({ taskId, language, context, editor, disabled, refresh }) {
  const { t } = useI18n();
  const dialog = useRef(null);
  const picker = useRef(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [preview, setPreview] = useState(null);
  const [undo, setUndo] = useState(null);
  const { revision, rows } = editor.data;
  const blocked = disabled || busy;
  const stale = preview && preview.revision !== revision;
  const canUndo = undo && undo.revision === revision;
  const url = fmt => documentUrl(taskId, language, context) + '/proof/' + fmt +
    '?revision=' + encodeURIComponent(revision);

  async function request(fmt, options) {
    const response = await fetch(url(fmt), { cache: 'no-store', ...options });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      if (response.status === 409) editor.reload();
      if (response.status === 413) throw new Error('proof_size');
      const known = ['version', 'rows', 'locked', 'size', 'formula', 'empty'];
      throw new Error(known.includes(error.detail) ? 'proof_' + error.detail : 'proof_invalid');
    }
    return response;
  }

  async function transfer(fmt, file) {
    if (blocked) return;
    setBusy(true);
    setNotice('');
    setPreview(null);
    try {
      if (file) {
        if (!['xlsx', 'json', 'srt'].includes(fmt)) throw new Error('proof_invalid');
        if (file.size > 8 * 1024 * 1024) throw new Error('proof_size');
        const body = new FormData();
        body.append('file', file);
        const response = await request(fmt, { method: 'POST', body });
        const diff = await response.json();
        if (!diff.rows.length) setNotice('proofUnchanged');
        else setPreview(diff);
      } else {
        const response = await request(fmt);
        const link = document.createElement('a');
        const name = response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1];
        if (!name) throw new Error('proof_invalid');
        link.download = [taskId, language, name].join('-');
        link.href = URL.createObjectURL(await response.blob());
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      }
    } catch (error) {
      setNotice(error.message?.startsWith('proof_') ? error.message : 'proof_invalid');
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (blocked || !preview || stale) return;
    setBusy(true);
    setNotice('');
    try {
      const previous = preview.rows.map(({ index }) => ({ index, target_text: rows[index].target_text }));
      const saved = await editor.mutate('PUT', { expected_revision: preview.revision, rows: preview.rows });
      setUndo(preview.restoring ? null : { revision: saved.revision, rows: previous, restoring: true });
      setPreview(null);
      setNotice(preview.restoring ? 'proofRestored' : 'proofSaved');
      refresh?.(taskId)?.catch?.(() => editor.reload());
    } catch (error) {
      setNotice(error.code === 'busy' ? 'documentBusyWait' :
        error.status === 409 ? 'proof_version' : 'documentSaveFailed');
    } finally {
      setBusy(false);
    }
  }

  return <>
    <button type="button" disabled={blocked} onClick={() => dialog.current.showModal()}
      className="ml-auto mr-2 rounded-md border border-indigo-200 px-2 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-50 dark:border-indigo-800 dark:text-indigo-300 dark:hover:bg-indigo-950">
      {t('proofTitle')}
    </button>
    <dialog ref={dialog} aria-label={t('proofTitle')} onCancel={e => { if (busy) e.preventDefault(); }}
      onClose={() => { setNotice(''); setPreview(null); }}
      className="m-auto max-h-[88vh] w-[min(94vw,680px)] overflow-auto rounded-2xl bg-white p-5 text-sm text-slate-800 shadow-xl backdrop:bg-slate-950/40 dark:bg-slate-900 dark:text-slate-100">
      <h3 className="text-lg font-semibold">{t('proofTitle')}</h3>
      <p className="mb-4 mt-1 font-medium text-indigo-600 dark:text-indigo-300">
        {t(context === 'dubbing' ? 'dubbingDocument' : 'translationDocument')} · {language} · {taskId}
      </p>
      {!preview && <>
        <p className="mb-2 font-semibold">{t('proofDownload')}</p>
        <div className="flex flex-wrap gap-2">{['xlsx', 'json', 'srt'].map(fmt =>
          <button type="button" className="app-secondary-button" key={fmt} disabled={blocked}
            onClick={() => transfer(fmt)}>{fmt.toUpperCase()}</button>)}</div>
        <p className="my-3 leading-relaxed">{t('proofInstructions')}</p>
        <input type="file" hidden accept=".xlsx,.json,.srt" ref={picker} onChange={e => {
          const file = e.target.files[0];
          e.target.value = '';
          if (file) transfer(file.name.split('.').pop().toLowerCase(), file);
        }} />
        <button type="button" className="app-primary-button" disabled={blocked}
          onClick={() => picker.current.click()}>{t('proofUpload')}</button>
      </>}
      {preview && !stale && <>
        <p className="mb-2 font-semibold">{t(preview.restoring ? 'proofUndo' : 'proofChanges')} · {preview.rows.length} / {rows.length}</p>
        <div className="max-h-[40vh] divide-y overflow-auto rounded-lg border dark:divide-slate-700 dark:border-slate-700">
          {preview.rows.map(({ index, target_text }) => <div key={index} className="whitespace-pre-wrap break-words p-3">
            <p className="mb-1 text-xs text-slate-500 dark:text-slate-400">#{index + 1} · {rows[index].source_text}</p>
            <del className="block text-rose-700 dark:text-rose-300">{rows[index].target_text}</del>
            <ins className="block text-emerald-700 no-underline dark:text-emerald-300">{target_text}</ins>
          </div>)}
        </div>
        {context === 'dubbing' && <p className="mt-2">{t('proofSpeech')}</p>}
      </>}
      {(stale || notice || busy) && <p role="status" className="mt-3 font-medium">{t(busy ? 'processing' : stale ? 'proof_version' : notice)}</p>}
      <div className="mt-5 flex flex-wrap justify-end gap-2">
        {canUndo && !preview && <button type="button" className="app-secondary-button mr-auto" disabled={blocked}
          onClick={() => { setNotice(''); setPreview(undo); }}>{t('proofUndo')}</button>}
        <button type="button" className="app-secondary-button" disabled={busy}
          onClick={() => dialog.current.close()}>{t(preview ? 'cancel' : 'proofClose')}</button>
        {preview && !stale && <button type="button" className="app-primary-button" disabled={blocked}
          onClick={save}>{t(preview.restoring ? 'proofRestore' : 'proofConfirm')}</button>}
      </div>
    </dialog>
  </>;
}
