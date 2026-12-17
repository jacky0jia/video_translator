import { useEffect, useRef, useState } from 'react';
import { useIndependentDocument } from '../hooks/useIndependentDocument';
import { openDocumentEdit, documentEditChanges } from '../utils/documentEdit';
import { dubbedMedia } from '../utils/independentDocument';
import { useI18n } from '../contexts/I18nContext';
import { useToast } from '../contexts/ToastContext';

export default function DubbingDocumentEditor({ task, language, onTaskRefresh }) {
  const {t} = useI18n();
  const toast = useToast();
  const {data, status, mutate, reload} = useIndependentDocument(task?.task_id, language, 'dubbing', task);
  const [edit, setEdit] = useState(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const mediaRef = useRef(null);
  const current = useRef(null);
  const identity = `${task?.task_id}:${language}`;
  current.current = identity;
  useEffect(() => { current.current = identity; return () => { current.current = null; }; }, [identity]);
  const perform = async (method, body, suffix = '') => {
    if(pending.current) return;
    const owner = identity;
    pending.current = true; setBusy(true);
    try {
      await mutate(method,body,suffix);
      if(current.current === owner) { setEdit(null); await onTaskRefresh?.(task.task_id); }
    } catch(error) {
      if(current.current === owner) {
        if(error.status === 409) setEdit(previous => previous ? {...previous,conflicted:true} : previous);
        toast(t(error.status === 409 ? 'documentConflict' : 'documentSaveFailed'), 'error');
      }
    } finally { pending.current = false; if(current.current === owner) setBusy(false); }
  };
  const save = () => {
    if(!edit || !data) return;
    if(edit.conflicted || !data.rows.some(row => row.index === edit.index)) return;
    let changes;
    try { changes = documentEditChanges(edit, data.audio_status); }
    catch(error) { return toast(t(error.message === 'audio' ? 'documentAudio_stale' : 'invalidSubtitleTime'),'error'); }
    if(!Object.keys(changes).length) return setEdit(null);
    perform('PUT',{expected_revision:edit.revision,rows:[{index:edit.index,...changes}]});
  };
  const media = dubbedMedia(data);
  return <section className="app-panel space-y-3 p-4">
    <h2 className="font-semibold">{t('dubbingDocument')}</h2>
    <p className="text-sm text-slate-500">{t('dubbingDocumentHint')}</p>
    {status === 'error' && <div role="alert">{t('documentLoadFailed')} <button onClick={reload}>{t('retrySubtitleLoad')}</button></div>}
    {status === 'loading' && <p role="status">{t('previewLoading')}</p>}
    {edit && !data?.rows.some(row => row.index === edit.index) && <div role="alert" className="rounded border border-amber-400 p-3">
      <p>{t('documentOrphanDraft')}</p>
      <textarea aria-label={t('documentUnsavedDraft')} readOnly value={edit.field === 'text' ? edit.value : `${edit.start} – ${edit.end}`} rows={3} className="my-2 w-full border bg-transparent p-2" />
      <button type="button" disabled={busy} onClick={() => setEdit(null)}>{t('cancel')}</button>
    </div>}
    {data && <>
      <p role="status" className="rounded bg-amber-50 p-2 text-sm text-amber-950">{t(`documentAudio_${data.audio_status}`)}</p>
      {data.upstream_changed && <p role="note" className="text-sm">{t('documentUpstreamChanged')}</p>}
      <button type="button" disabled={busy || !!edit} className="rounded bg-indigo-600 px-3 py-2 text-sm text-white disabled:opacity-50" onClick={()=>perform('POST',{expected_revision:data.revision},'/from-translation')}>{t(data.revision === '0' ? 'createDubbingDocument' : 'replaceDubbingDocument')}</button>
      {media && (data.video_path ? <video key={media} ref={mediaRef} src={media} controls className="w-full rounded" /> : <audio key={media} ref={mediaRef} src={media} controls className="w-full" />)}
      <div className="max-h-96 overflow-auto"><table className="w-full text-left text-sm"><thead><tr><th>{t('time')}</th><th>{t('dubbingDocument')}</th></tr></thead><tbody>{data.rows.map(row=><tr key={row.index} className="border-t border-slate-200 dark:border-slate-700"><td className="p-2 align-top">
        <button type="button" disabled={!media} onClick={()=>{if(mediaRef.current){mediaRef.current.currentTime=row.start; mediaRef.current.play().catch(()=>{});}}}>{row.start.toFixed(2)} – {row.end.toFixed(2)}</button>
        <button type="button" disabled={busy || data.audio_status !== 'current'} className="ml-2 disabled:opacity-30" aria-label={`${t('editTime')} #${row.index+1}`} onClick={()=>setEdit(openDocumentEdit(data,row,'time'))}>✎</button>
      </td><td className="p-2">
        {row.precision === 'approximate' && <span className="block text-xs text-amber-700">{t('documentApproximateTiming')}</span>}
        {edit?.index===row.index ? <div className="space-y-2">{edit.field==='text' ? <textarea aria-label={t('dubbingDocument')} disabled={busy} value={edit.value} onChange={e=>setEdit({...edit,value:e.target.value})} rows={3} className="w-full rounded border bg-transparent p-2" /> : <div><input aria-label={t('startTime')} value={edit.start} onChange={e=>setEdit({...edit,start:e.target.value})} className="w-24 border bg-transparent"/><input aria-label={t('endTime')} value={edit.end} onChange={e=>setEdit({...edit,end:e.target.value})} className="w-24 border bg-transparent"/></div>}{edit.conflicted && <p role="alert">{t('documentConflictDiscard')}</p>}<button disabled={busy || edit.conflicted} onClick={save} className="mr-3 text-green-600">{t('save')}</button><button disabled={busy} onClick={()=>setEdit(null)}>{t('cancel')}</button></div> : <button type="button" disabled={busy} onClick={()=>setEdit(openDocumentEdit(data,row,'text'))} className="block min-h-8 w-full whitespace-pre-wrap text-left">{row.target_text || t('emptySubtitleEdit')}</button>}
      </td></tr>)}</tbody></table></div>
    </>}
  </section>;
}
