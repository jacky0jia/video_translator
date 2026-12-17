function identity(path) {
  if (typeof path !== "string") return path;
  try { return decodeURIComponent(path); } catch { return path; }
}
export function exportItems(task, t) {
  const format = (task?.last_subtitle_format || 'srt').toLowerCase();
  const subtitlePath = task?.subtitle_outputs?.[format];
  const items = [];
  const originalOutputs = task?.translation_subtitle_outputs || {};
  for (const [language, outputs] of Object.entries(originalOutputs)) {
    const label = language === 'source' ? t('originalOnly') : `${language} ${t('translationDocument')}`;
    for (const [extension, path] of Object.entries(outputs || {})) items.push({type:'subtitle', label, meta:extension.toUpperCase(), path});
  }
  const ownedDubbingPaths = new Set(Object.values(task?.dubbing_documents || {}).flatMap(document => Object.values(document.subtitle_outputs || {})).map(identity));
  if (!Object.keys(originalOutputs).length && subtitlePath && !ownedDubbingPaths.has(identity(subtitlePath))) items.push({type:'subtitle', label:t('translationDocument'), meta:format.toUpperCase(), path:subtitlePath});
  if(task?.burn_path) items.push({type:'video', label:t('hardSubtitleVideo'), meta:'MP4', path:task.burn_path});
  for(const [language, document] of Object.entries(task?.dubbing_documents || {})) {
    const current = !!document.audio_id && document.audio_speech === document.speech && document.audio_nominal === document.nominal;
    const prefix = `${language} ${t('dubbingDocument')}`;
    for(const [extension,path] of Object.entries(document.subtitle_outputs || {})) items.push({type:'subtitle',label:prefix,meta:extension.toUpperCase(),path,stale:!current || document.exports_revision !== document.revision});
    if(document.audio_path) items.push({type:'audio',label:`${language} ${t('targetDubbing')}`,meta:'WAV',path:document.audio_path,stale:!current});
    if(document.video_path) items.push({type:'video',label:`${language} ${t('dubbedVideo')}`,meta:'MP4',path:document.video_path,stale:!current});
  }
  // Keep historical artifacts visible without asserting that they match a manuscript.
  if(!Object.keys(task?.dubbing_documents || {}).length && task?.last_process_route !== 'subtitles') {
    if(task?.dubbing_audio_path) items.push({type:'audio',label:t('targetDubbing'),meta:t('documentAudio_unknown'),path:task.dubbing_audio_path});
    if(task?.dubbing_video_path) items.push({type:'video',label:t('dubbedVideo'),meta:t('documentAudio_unknown'),path:task.dubbing_video_path});
  }
  const unique = [...new Map(items.map(item => [`${item.type}:${identity(item.path)}`, item])).values()];
  for (const item of unique) {
    item.key = `${item.type}:${identity(item.path)}`;
    item.physicalAvailable = task?.output_availability?.[item.path];
    item.available = item.stale ? false : item.physicalAvailable;
    item.unavailableReason = item.physicalAvailable === false ? 'outputFileUnavailable'
      : item.stale ? 'documentOutputStale' : item.physicalAvailable === undefined
      ? 'outputAvailabilityUnknown' : 'outputFileUnavailable';
    if(item.stale) item.meta += ` · ${t('documentOutputStale')}`;
  }
  return unique;
}
