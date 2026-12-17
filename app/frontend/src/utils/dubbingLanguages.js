export function dubbingLanguages(task) {
  return [...new Set([
    ...Object.keys(task?.translations || {}),
    ...Object.entries(task?.dubbing_documents || {}).filter(([,document]) => Boolean(document?.path)).map(([language]) => language),
  ])];
}
export function selectedDubbingLanguage(task, selected) {
  const languages = dubbingLanguages(task);
  if(selected && task && selected.taskId === task.task_id && languages.includes(selected.language)) return selected.language;
  return (task?.target_lang || '').split(',').map(language => language.trim()).find(language => languages.includes(language)) || languages[0] || '';
}
