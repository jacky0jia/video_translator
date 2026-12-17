import { useCallback, useEffect, useRef, useState } from 'react';
import UploadForm from './components/UploadForm';
import HistoryList from './components/HistoryList';
import VideoPreview from './components/VideoPreview';
import ControlPanel from './components/ControlPanel';
import ExportPanel from './components/ExportPanel';
import SettingsModal from './components/SettingsModal';
import AppLogo from './components/AppLogo';
import { useTaskSSE } from './hooks/useTaskSSE';
import { useToast } from './contexts/ToastContext';
import { useI18n } from './contexts/I18nContext';
import { useTheme } from './contexts/ThemeContext';
import { createTaskRequestScope } from './utils/taskRequestScope';
import { acceptTaskState, olderTaskState } from './utils/taskStateVersion';
import { useTaskProcessing } from './hooks/useTaskProcessing';
import { burnSubtitleTracks } from './hooks/taskProcessingState';

const ACTIVE_STATUSES = new Set([
  'pending', 'extracting_audio', 'waiting_for_gpu', 'switching_model', 'transcribing',
  'translating', 'pipeline_starting', 'pipeline_transcribing', 'pipeline_translating', 'pipeline_translated',
  'pipeline_dubbing', 'pipeline_cancelling', 'burning', 'dubbing',
]);

function StatusDot({ status }) {
  const color = status === 'completed' || status === 'transcribed'
    ? 'bg-emerald-500'
    : status === 'failed' || status === 'translation_failed'
      ? 'bg-red-500'
      : ACTIVE_STATUSES.has(status) ? 'bg-indigo-500' : 'bg-slate-400';
  return <span className={`inline-block h-2 w-2 rounded-full ${color}`} />;
}

function IconButton({ label, onClick, children }) {
  return <button type="button" onClick={onClick} className="app-icon-button" aria-label={label} title={label}>{children}</button>;
}

export default function App() {
  const showToast = useToast();
  const { t, lang, setLanguage } = useI18n();
  const { theme, toggleTheme } = useTheme();
  const [tasks, setTasks] = useState([]);
  const [currentTask, setCurrentTask] = useState(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [listeningTaskId, setListeningTaskId] = useState(null);
  const [highlightTaskId, setHighlightTaskId] = useState(null);
  const [mobilePage, setMobilePage] = useState('preview');
  const requestScope = useRef(null);
  if (!requestScope.current) requestScope.current = createTaskRequestScope();
  const uploadPlaceholder = useRef(null);

  const fetchTasks = useCallback(async () => {
    const ticket = requestScope.current.beginList();
    try {
      const response = await fetch('/api/tasks');
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Unable to load tasks');
      if (!requestScope.current.acceptsList(ticket)) return;
      const next = (data.tasks || []).sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
      setTasks(previous => next.map(item => {
        const prior = previous.find(old => old.task_id === item.task_id);
        return olderTaskState(item, prior) ? prior : item;
      }));
    } catch (error) {
      console.error('Failed to fetch tasks', error);
    }
  }, []);

  const readSelectedTask = useCallback(async taskId => {
    const ticket = requestScope.current.beginDetail(taskId);
    if (!ticket) return;
    try {
      const response = await fetch(`/api/tasks/${taskId}`, { cache: 'no-store' });
      const data = await response.json();
      if (!requestScope.current.acceptsDetail(ticket)) return;
      if (!response.ok) throw new Error(data.detail || 'Unable to load task');
      if (data.task?.task_id !== taskId) throw new Error('Unable to load task');
      if (!acceptTaskState(taskId, data.task)) return;
      setCurrentTask(data.task);
    } catch (error) {
      if (requestScope.current.acceptsDetail(ticket)) showToast(error.message, 'error');
    }
  }, [showToast]);

  const loadTask = useCallback(async taskId => {
    requestScope.current.select(taskId);
    const cached = tasks.find(item => item.task_id === taskId) || null;
    setCurrentTask(cached);
    setHighlightTaskId(null);
    setMobilePage('preview');
    await readSelectedTask(taskId);
  }, [tasks, readSelectedTask]);

  const refreshTask = useCallback(async taskId => {
    // A background completion must never navigate to its originating task.
    await Promise.all([fetchTasks(), readSelectedTask(taskId)]);
  }, [fetchTasks, readSelectedTask]);

  const processing = useTaskProcessing({ task: currentTask, onTaskRefresh: refreshTask });
  const { burn, route, subtitleContent, subtitleStyle, setSubtitleStyle,
    showSource, showTarget, setShowSource, setShowTarget, setSubtitleContent } = processing;
  const burnTracks = burnSubtitleTracks(subtitleContent, burn);

  useTaskSSE(listeningTaskId, event => {
    requestScope.current.invalidateList();
    // Keep the first detail load alive when upload completion has no cached task.
    if (currentTask?.task_id === listeningTaskId && requestScope.current.selectedId() === listeningTaskId) requestScope.current.invalidateDetail();
    setTasks(previous => previous.map(item => item.task_id === listeningTaskId ? { ...item, ...event } : item));
    setCurrentTask(previous => previous?.task_id === listeningTaskId ? { ...previous, ...event } : previous);
    if (['transcribed', 'completed', 'failed', 'translation_failed', 'cancelled'].includes(event.status)) {
      setListeningTaskId(null);
      refreshTask(listeningTaskId);
    }
  }, currentTask?.task_id === listeningTaskId ? currentTask?.state_revision : undefined);

  useEffect(() => { fetchTasks(); }, [fetchTasks]);

  const retryTask = async taskId => {
    const response = await fetch(`/api/tasks/${taskId}/retry`, { method: 'POST' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      showToast(data.detail || 'Retry failed', 'error');
      return;
    }
    setListeningTaskId(taskId);
    setHighlightTaskId(taskId);
    await refreshTask(taskId);
  };

  const pageVisible = page => mobilePage === page ? 'block' : 'hidden lg:block';
  const rightVisible = mobilePage === 'process' || mobilePage === 'export' ? 'flex' : 'hidden lg:flex';

  return (
    <div className={theme === 'dark' ? 'dark' : ''}>
      <div className="app-page">
        <div className="app-window">
          <header className="app-topbar">
            <AppLogo />
            <div className="app-current-task min-w-0">
              <span className="app-current-label">{t('workspaceLabel')}</span>
              <strong className="block truncate text-sm font-semibold sm:text-base">{currentTask?.filename || t('workspaceTitle')}</strong>
              <span className="flex items-center gap-1.5 truncate text-xs text-slate-500 dark:text-slate-400"><StatusDot status={currentTask?.status} />{currentTask ? `${currentTask.status || 'ready'} · ${currentTask.target_lang || t('legacyTask')}` : t('workspaceHint')}</span>
            </div>
            <div className="flex items-center gap-2">
              <IconButton label={theme === 'dark' ? 'Use light theme' : 'Use dark theme'} onClick={toggleTheme}>
                {theme === 'dark' ? <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg> : <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M20.4 15.4A9 9 0 0 1 8.6 3.6 9 9 0 1 0 20.4 15.4Z"/></svg>}
              </IconButton>
              <button type="button" onClick={() => setLanguage(lang === 'zh' ? 'en' : 'zh')} className="app-icon-button text-xs font-semibold" aria-label="Switch interface language">{lang === 'zh' ? 'EN' : '中'}</button>
              <IconButton label="Settings" onClick={() => setSettingsOpen(true)}><svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.6v.2h-4V21a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9A1.7 1.7 0 0 0 3 14H2.8v-4H3a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1A1.7 1.7 0 0 0 9 4.6 1.7 1.7 0 0 0 10 3V2.8h4V3a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.6 1h.2v4H21a1.7 1.7 0 0 0-1.6 1Z"/></svg></IconButton>
            </div>
          </header>

          <main className="app-layout">
            <aside data-page="tasks" className={`${pageVisible('tasks')} min-w-0 space-y-3 lg:max-h-[calc(100vh-7.5rem)] lg:overflow-y-auto`}>
              <UploadForm onUploadStart={(filename, targetLang) => {
                const placeholder = { task_id: `pending-${Date.now()}`, filename, target_lang: targetLang, status: 'uploading', progress_percent: 0, created_at: new Date().toISOString() };
                setTasks(previous => [placeholder, ...previous]);
                requestScope.current.invalidateList();
                requestScope.current.select(placeholder.task_id);
                uploadPlaceholder.current = placeholder.task_id;
                setCurrentTask(placeholder);
                setHighlightTaskId(placeholder.task_id);
              }} onUpload={taskId => {
                setListeningTaskId(taskId); setHighlightTaskId(taskId);
                if (requestScope.current.selectedId() === uploadPlaceholder.current) loadTask(taskId);
                fetchTasks();
              }} />
              <HistoryList tasks={tasks} onSelect={loadTask} onRefresh={() => refreshTask(requestScope.current.selectedId())} onRetry={retryTask} onDelete={ids => {
                requestScope.current.invalidateList();
                setTasks(previous => previous.filter(item => !ids.includes(item.task_id)));
                if (ids.includes(requestScope.current.selectedId())) { requestScope.current.select(null); setCurrentTask(null); }
                if (ids.includes(listeningTaskId)) setListeningTaskId(null);
              }} onDeleteAll={() => {
                requestScope.current.invalidateList(); requestScope.current.select(null);
                setTasks([]); setCurrentTask(null); setListeningTaskId(null);
              }} highlightTaskId={highlightTaskId} selectedTaskId={currentTask?.task_id} />
            </aside>

            <section data-page="preview" className={`${pageVisible('preview')} min-w-0`}>
              <VideoPreview previewRoute={route} task={currentTask} subtitleStyle={subtitleStyle}
                onSubtitleStyleChange={setSubtitleStyle} showSource={burn ? burnTracks.show_source : showSource}
                showTarget={burn ? burnTracks.show_target : showTarget}
                onShowSourceChange={burn ? checked => setSubtitleContent(checked ? 'bilingual' : 'translated') : setShowSource}
                onShowTargetChange={burn
                  ? route === 'subtitles' ? checked => setSubtitleContent(checked ? 'bilingual' : 'original') : undefined
                  : setShowTarget}
                burnEnabled={burn} burnContentDisabled={processing.running} onTaskRefresh={refreshTask} />
            </section>

            <aside className={`${rightVisible} min-w-0 flex-col gap-3 lg:max-h-[calc(100vh-7.5rem)] lg:overflow-y-auto`}>
              <div data-page="process" className={mobilePage === 'export' ? 'hidden lg:block' : 'block'}><ControlPanel task={currentTask} processing={processing} onNavigate={setMobilePage} /></div>
              <div data-page="export" className={mobilePage === 'process' ? 'hidden lg:block' : 'block'}><ExportPanel task={currentTask} onNavigate={setMobilePage} /></div>
            </aside>
          </main>

          <nav className="app-mobile-nav" aria-label="Main navigation">{[
            ['tasks', 'navTasks', 'M4 5h16M4 12h16M4 19h16'], ['preview', 'navPreview', 'M3 5h18v14H3zM9 9l6 3-6 3z'], ['process', 'navProcess', 'M12 3v18M3 12h18'], ['export', 'navExport', 'M12 3v12m0 0 4-4m-4 4-4-4M5 20h14'],
          ].map(([page, labelKey, path]) => <button key={page} type="button" onClick={() => setMobilePage(page)} aria-current={mobilePage === page ? 'page' : undefined}><svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path strokeLinecap="round" strokeLinejoin="round" d={path}/></svg><span>{t(labelKey)}</span></button>)}</nav>
        </div>
        {settingsOpen && <SettingsModal onClose={() => setSettingsOpen(false)} />}
      </div>
    </div>
  );
}
