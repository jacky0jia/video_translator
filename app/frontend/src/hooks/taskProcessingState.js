export const ACTIVE_TASK_STATUSES = new Set([
  'pending', 'extracting_audio', 'waiting_for_gpu', 'switching_model', 'transcribing',
  'translating', 'pipeline_transcribing', 'pipeline_translating', 'pipeline_translated',
  'pipeline_dubbing', 'pipeline_cancelling', 'burning', 'dubbing',
]);

export const STANDALONE_TRANSCRIPTION_STATUSES = new Set([
  'pending', 'extracting_audio', 'waiting_for_gpu', 'switching_model', 'transcribing',
]);

export function stageId(status) {
  const value = String(status).toLowerCase();
  if (value.includes('transcrib') || value === 'asr') return 'transcribe';
  if (value.includes('translat')) return 'translate';
  if (value.includes('dubb') || value === 'tts' || value.includes('synth')) return 'dub';
  if (value.includes('burn') || value.includes('render')) return 'render';
  return '';
}

export function stageIdForEvent(event, currentStage = '') {
  if (event?.status === 'dubbing_completed') return '';
  return stageId(event?.pipeline_stage)
    || stageId(event?.gpu_stage)
    || stageId(event?.status)
    || currentStage;
}

export function isStandaloneTranscriptionEvent(event) {
  if (!STANDALONE_TRANSCRIPTION_STATUSES.has(event?.status)) return false;
  if (event?.pipeline_cleanup_pending || event?.pipeline_status === 'cancelling' || event?.pipeline_status === 'processing'
    || String(event?.pipeline_stage || '').startsWith('pipeline_')) return false;
  const stage = stageId(event?.gpu_stage);
  return !stage || stage === 'transcribe';
}

export function stageProgressForEvent(event, previous = 0) {
  const status = String(event?.status || '');
  if (event?.pipeline_status === 'completed' || ['completed', 'dubbing_completed', 'burning_completed'].includes(status)) return 100;
  // Pipeline progress_percent is an overall milestone, not progress inside the new stage.
  if (status.startsWith('pipeline_') || (String(event?.pipeline_stage || '').startsWith('pipeline_')
    && !['transcribing', 'extracting_audio', 'translating', 'dubbing', 'burning'].includes(status))) return 0;
  const raw = ['dubbing', 'burning'].includes(status) ? (event?.progress ?? event?.progress_percent) : event?.progress_percent;
  if (raw === null || raw === undefined || raw === '') return previous;
  const numeric = Number(raw);
  return Number.isFinite(numeric) ? Math.max(0, Math.min(100, Math.round(numeric))) : previous;
}

export function completedStageIds(task, targetLang, route = 'subtitles') {
  const completed = [];
  if (task?.transcription_path) completed.push('transcribe');
  const translated = task?.translations?.[targetLang]
    || (task?.target_lang === targetLang && task?.translation_path);
  const document = task?.dubbing_documents?.[targetLang];
  const manuscript = document?.path;
  const available = path => Boolean(path) && task?.output_availability?.[path] !== false;
  const boundDubbed = manuscript && document.audio_id && document.speech && document.nominal
    && document.audio_speech === document.speech && document.audio_nominal === document.nominal
    && available(document.audio_path) && (available(document.raw_video_path) || available(document.video_path));
  const legacyDubbed = !manuscript && task?.dubbing_status === 'completed'
    && (!task?.dubbing_target_lang || task.dubbing_target_lang === targetLang)
    && (task?.dubbing_audio_path || task?.dubbing_video_path);
  const dubbed = boundDubbed || legacyDubbed;
  // Legacy completed dubbing is evidence too; a subtitle translation alone
  // cannot claim that the independent spoken translation has been generated.
  if (route === 'dubbing' ? manuscript || dubbed : translated) completed.push('translate');
  if (dubbed) completed.push('dub');
  const boundRendered = boundDubbed && task?.burn_status === 'completed'
    && available(document.video_path) && document.video_path !== document.raw_video_path;
  const originalRendered = task?.burn_status === 'completed' && available(task?.burn_path);
  const legacyRendered = legacyDubbed
    && (task?.dubbing_burn_subtitles === true || task?.dubbing_end_note_enabled === true) && task?.dubbing_video_path;
  const rendered = route === 'dubbing' ? boundRendered || legacyRendered : originalRendered || legacyRendered;
  if (rendered) completed.push('render');
  return completed;
}

export function selectedWorkflowState(state, completedStages, requiredStages, t = value => value) {
  // Task-level completion may belong to another output route. Switching the
  // form must not manufacture completed stages or mutate the saved task.
  if (!state.running && state.status === 'completed'
    && requiredStages.some(stage => !completedStages.includes(stage))) {
    return { ...state, status: 'ready', progress: 0, currentStage: '', message: t('readyToProcess') };
  }
  return state;
}

export const STAGE_MESSAGES = {
  pipeline_transcribing: 'pipeline_transcribing',
  pipeline_translating: 'pipeline_translating',
  pipeline_translated: 'pipeline_translated',
  pipeline_dubbing: 'pipeline_dubbing',
  pipeline_rendering: 'pipeline_rendering',
  burning: 'burning',
  burning_completed: 'burnComplete',
  dubbing_completed: 'dubbingCompleted',
};

function formatMessage(template, values) {
  return Object.entries(values).reduce(
    (message, [key, value]) => message.replaceAll(`{${key}}`, String(value)),
    template,
  );
}

export function localizedTaskMessage(task, t = value => value) {
  const status = String(task?.status || '');
  const rawMessage = String(task?.message || '');
  const pipelineKey = STAGE_MESSAGES[task?.pipeline_stage] || STAGE_MESSAGES[status];
  if (status === 'burning' && task?.video_codec && ['software_encoding', 'source_codec_encoding'].includes(rawMessage)) {
    return formatMessage(t(rawMessage === 'software_encoding' ? 'softwareVideoEncoding' : 'sourceCodecVideoEncoding'), {
      codec: task.video_codec,
    });
  }
  if (status === 'dubbing') {
    const speech = rawMessage.match(/正在合成语音\s*(\d+)\s*\/\s*(\d+)/);
    if (speech) return formatMessage(t('synthesizingSpeechChunk'), { current: speech[1], total: speech[2] });
    if (/正在准备配音/.test(rawMessage)) return t('preparingDubbing');
    if (/正在对齐时间轴/.test(rawMessage)) return t('aligningDubbing');
    if (/正在合并音视频/.test(rawMessage)) return t('muxingDubbedVideo');
  }
  if (status === 'translating') {
    const batch = rawMessage.match(/^(\d+)\s*\/\s*(\d+)$/);
    if (batch) return formatMessage(t('translatingBatch'), { current: batch[1], total: batch[2] });
    return t('translating');
  }
  if (pipelineKey && status !== 'transcribing' && status !== 'extracting_audio') return t(pipelineKey);
  if (status === 'extracting_audio') return t('extractingAudio');
  if (status !== 'transcribing') return rawMessage;

  const chunk = rawMessage.match(/(?:正在转录第|transcribing\s+(?:chunk|segment))\s*(\d+)\s*\/\s*(\d+)\s*(?:段)?/i);
  if (chunk) {
    return formatMessage(t('transcribingChunk'), { current: chunk[1], total: chunk[2] });
  }
  const duration = rawMessage.match(/(?:音频时长|audio duration)\s*([\d.]+)\s*(?:秒|seconds?)/i);
  if (duration) {
    return formatMessage(t('splittingAudio'), { duration: duration[1] });
  }
  if (/正在运行语音识别|running speech recognition/i.test(rawMessage)) {
    return t('runningSpeechRecognition');
  }
  if (/识别完成.*整理结果|finishing (?:the )?transcription/i.test(rawMessage)) {
    return t('finishingTranscription');
  }
  if (/转录完成.*保存结果|saving (?:the )?transcription/i.test(rawMessage)) {
    return t('savingTranscription');
  }
  if (/正在转录音频|transcribing audio/i.test(rawMessage)) return t('transcribing');
  return rawMessage || t('transcribing');
}

const DUBBING_RETRANSLATION_PATTERNS = [
  /自然配音内容过长/,
  /dubbing content is too long/i,
  /timing limit reached/i,
];

export function retryPlanForFailure(failedStage, failureMessage, route) {
  const stage = String(failedStage || '');
  if (stage.includes('translat')) {
    return { forceTranslate: true, forceDub: route === 'dubbing', resume: true };
  }
  if (stage.includes('dubb')) {
    const forceTranslate = DUBBING_RETRANSLATION_PATTERNS.some(pattern => (
      pattern.test(String(failureMessage || ''))
    ));
    return { forceTranslate, forceDub: true, resume: true };
  }
  return { resume: true };
}

export function burnSubtitleTracks(subtitleContent, burn = true) {
  return {
    show_source: Boolean(burn && ['original', 'bilingual'].includes(subtitleContent)),
    show_target: Boolean(burn && subtitleContent !== 'original'),
  };
}

export function standaloneTranscriptionCompletion(event, t = value => value) {
  if (event?.status !== 'transcribed') return null;
  return {
    running: false,
    status: 'ready',
    progress: 0,
    currentStage: '',
    message: t('readyToProcess'),
  };
}

export function deriveTaskProcessingState(task, t = value => value) {
  const persistedStatus = task?.status || '';
  const standaloneDubbingTerminal = persistedStatus === 'dubbing'
    && task?.pipeline_status !== 'processing' && task?.pipeline_status !== 'cancelling'
    && ['completed', 'failed', 'cancelled'].includes(task?.dubbing_status)
    ? task.dubbing_status : null;
  if (task?.pipeline_cleanup_pending || task?.pipeline_status === 'cancelling') {
    return { running: true, status: 'cancelling',
      progress: Math.max(0, Math.min(100, Number(task?.progress_percent) || 0)),
      currentStage: stageId(task?.cancelled_stage || task?.pipeline_stage), message: t('pipelineStopping') };
  }
  const standaloneBurnRunning = task?.burn_status === 'processing' && task?.pipeline_status !== 'processing';
  if (task?.pipeline_status === 'awaiting_review' || persistedStatus === 'awaiting_review') {
    return { running: false, status: 'awaiting_review', progress: 0,
      currentStage: '', message: t('translationReviewRequired') };
  }
  if (task?.pipeline_status === 'awaiting_dubbing_edit' || persistedStatus === 'awaiting_dubbing_edit') {
    return { running: false, status: 'awaiting_dubbing_edit', progress: 0,
      currentStage: 'dub', message: t('dubbingManualEditRequired') };
  }
  const persistedStage = standaloneBurnRunning
    ? 'burning' : task?.pipeline_stage || task?.gpu_stage || persistedStatus;
  const running = task?.pipeline_status === 'processing'
    || task?.dubbing_status === 'processing'
    || task?.burn_status === 'processing'
    || (ACTIVE_TASK_STATUSES.has(persistedStatus) && !standaloneDubbingTerminal);
  const hasPersistedProgress = task?.progress_percent !== null && task?.progress_percent !== undefined;
  const numericProgress = Number(task?.progress_percent);
  const progress = running
    ? stageProgressForEvent(standaloneBurnRunning ? { ...task, status: 'burning', pipeline_status: null } : task)
    : (hasPersistedProgress && Number.isFinite(numericProgress) ? numericProgress : 0);

  if (running) {
    const currentStage = stageId(persistedStage)
      || (STANDALONE_TRANSCRIPTION_STATUSES.has(persistedStatus) ? 'transcribe' : '');
    const standaloneTranscription = currentStage === 'transcribe'
      && STANDALONE_TRANSCRIPTION_STATUSES.has(persistedStatus);
    const standaloneMessage = standaloneTranscription && persistedStatus === 'switching_model'
      ? t('preparingTranscriptionModel')
      : standaloneTranscription && persistedStatus === 'waiting_for_gpu'
        ? t('waitingForTranscriptionModel')
        : standaloneTranscription && persistedStatus === 'pending'
          ? t('transcriptionQueued')
          : '';
    return {
      running: true,
      status: 'processing',
      progress,
      currentStage,
      message: standaloneMessage || localizedTaskMessage(task, t) || t('processing'),
    };
  }
  if (task?.pipeline_status === 'awaiting_compression') {
    return { running: false, status: 'awaiting_compression', progress,
      currentStage: 'dub', message: t('compressionApprovalRequired') };
  }
  // Legacy standalone burn failures may coexist with an older pipeline's
  // completed flag. Do not let that historical flag hide the latest failure.
  if (task?.last_process_route === 'subtitles' && task?.last_burn_enabled === true &&
      task?.burn_status === 'failed' && persistedStatus !== 'translating') {
    return { running: false, status: 'failed', progress, currentStage: 'render',
      message: task.burn_error || task.message || t('statusFailed') };
  }
  if (standaloneDubbingTerminal === 'failed') {
    return { running: false, status: 'failed', progress, currentStage: 'dub',
      message: task?.dubbing_error || task?.message || t('statusFailed') };
  }
  if (standaloneDubbingTerminal === 'cancelled') {
    return { running: false, status: 'cancelled', progress, currentStage: '',
      message: task?.dubbing_error || task?.message || t('pipelineCancelled') };
  }
  if (standaloneDubbingTerminal === 'completed') {
    return { running: false, status: 'completed', progress: 100,
      currentStage: '', message: t('allOutputsReady') };
  }
  if (task?.pipeline_status === 'failed' || ['failed', 'translation_failed'].includes(persistedStatus)) {
    return {
      running: false,
      status: 'failed',
      progress,
      currentStage: stageId(task?.failed_stage || persistedStage),
      message: task?.message || t('statusFailed'),
    };
  }
  if (task?.pipeline_status === 'cancelled' || persistedStatus === 'cancelled') {
    return {
      running: false,
      status: 'cancelled',
      progress,
      currentStage: '',
      message: task?.message || t('pipelineCancelled'),
    };
  }
  if (task?.pipeline_status === 'completed' || persistedStatus === 'completed') {
    return {
      running: false,
      status: 'completed',
      progress: 100,
      currentStage: '',
      message: t('allOutputsReady'),
    };
  }
  return {
    running: false,
    status: 'ready',
    progress: 0,
    currentStage: '',
    message: t('readyToProcess'),
  };
}
