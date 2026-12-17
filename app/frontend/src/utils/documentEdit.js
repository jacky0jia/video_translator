export function openDocumentEdit(document, row, field, start = String(row.start), end = String(row.end)) {
  return {index:row.index, field, revision:document.revision, original:{...row}, value:row.target_text, start, end, initialStart:start, initialEnd:end};
}
export function documentEditChanges(edit, audioStatus) {
  if(edit.field !== 'time') return edit.value === edit.original.target_text ? {} : {target_text:edit.value};
  if(edit.start === edit.initialStart && edit.end === edit.initialEnd) return {};
  const start = edit.start === edit.initialStart ? edit.original.start : Number(edit.start);
  const end = edit.end === edit.initialEnd ? edit.original.end : Number(edit.end);
  if(!edit.start.trim() || !edit.end.trim() || !Number.isFinite(start) || !Number.isFinite(end) || start<0 || end<=start) throw new Error('time');
  if(start === edit.original.start && end === edit.original.end) return {};
  if(audioStatus !== 'current') throw new Error('audio');
  return {start,end};
}
