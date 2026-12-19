const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const esbuild = require('../app/frontend/node_modules/esbuild');

// Run the actual hook, including dependency-aware effect cleanup. All network,
// timers and settings are local fakes; no backend or model is invoked.
function harness(initialTask, { automaticVoices = true, automaticSave = true, showSource = true, showTarget = true } = {}) {
  const cells = [], requests = [], saves = [], toasts = [], refreshes = [], timers = new Map();
  const listeners = new Map();
  let index = 0, dirty = false, view, selected = initialTask, stream;
  let layout = [], effects = [], timerId = 0, stateWrites = 0, refreshHold;
  const changed = (a, b) => !a || !b || a.length !== b.length || a.some((value, i) => !Object.is(value, b[i]));
  function effect(queue, fn, deps) {
    const slot = index++, previous = cells[slot];
    if (changed(previous?.deps, deps)) {
      cells[slot] = { deps, cleanup: previous?.cleanup, fn };
      queue.push(() => { cells[slot].cleanup?.(); cells[slot].cleanup = fn(); });
    }
  }
  const react = {
    useState(initial) {
      const slot = index++;
      if (!(slot in cells)) cells[slot] = { value: typeof initial === 'function' ? initial() : initial };
      return [cells[slot].value, next => {
        stateWrites++;
        const value = typeof next === 'function' ? next(cells[slot].value) : next;
        if (!Object.is(value, cells[slot].value)) { cells[slot].value = value; dirty = true; }
      }];
    },
    useRef(initial) { const slot = index++; return cells[slot] ||= { current: initial }; },
    useMemo(fn, deps) {
      const slot = index++;
      if (changed(cells[slot]?.deps, deps)) cells[slot] = { value: fn(), deps };
      return cells[slot].value;
    },
    useCallback(fn, deps) { return react.useMemo(() => fn, deps); },
    useEffect(fn, deps) { effect(effects, fn, deps); },
    useLayoutEffect(fn, deps) { effect(layout, fn, deps); },
  };
  const root = path.resolve(__dirname, '../app/frontend/src');
  function compile(name, requireModule) {
    const mod = { exports: {} };
    vm.runInNewContext(esbuild.transformSync(fs.readFileSync(path.join(root, name), 'utf8'), { format: 'cjs' }).code, {
      module: mod, exports: mod.exports, require: requireModule,
      URLSearchParams, AbortController, console,
      window: { addEventListener: (key, fn) => listeners.set(key, fn), removeEventListener: key => listeners.delete(key) },
      setTimeout: (fn, delay) => { timers.set(++timerId, { fn, delay }); return timerId; },
      clearTimeout: id => timers.delete(id),
      fetch: (url, options) => {
        const response = (data, ok = true, status = ok ? 200 : 500) => ({ ok, status, json: async () => data });
        if (url === '/api/dubbing/voices' && automaticVoices) {
          return Promise.resolve(response({ voices: [{ id: 'voice', language: 'zh' }], tts_mode: 'qwen' }));
        }
        if (url.endsWith('/workflow-options')) {
          saves.push({ url, body: JSON.parse(options.body) });
          if (automaticSave) return Promise.resolve(response({ workflow_options: JSON.parse(options.body) }));
        }
        return new Promise((resolve, reject) => requests.push({ url, options, reject,
          respond: (data, ok, status) => resolve(response(data, ok, status)),
        }));
      },
    });
    return mod.exports;
  }
  const scope = compile('hooks/useTaskScope.js', () => react);
  const state = compile('hooks/taskProcessingState.js');
  const workflow = compile('hooks/useWorkflowOptions.js', () => react);
  let t = key => key;
  const notify = (...args) => toasts.push(args);
  const onTaskRefresh = id => {
    refreshes.push(id);
    if (refreshHold) { const held = refreshHold; refreshHold = null; return held.promise; }
    return Promise.resolve();
  };
  const hook = compile('hooks/useTaskProcessing.js', name => {
    if (name === 'react') return react;
    if (name.endsWith('useTaskScope')) return scope;
    if (name.endsWith('taskProcessingState')) return state;
    if (name.endsWith('useWorkflowOptions')) return workflow;
    if (name.endsWith('useTaskSSE')) return { useTaskSSE: (id, callback) => { stream = { id, callback }; } };
    if (name.endsWith('ToastContext')) return { useToast: () => notify };
    if (name.endsWith('I18nContext')) return { useI18n: () => ({ t }) };
    if (name.endsWith('VideoOutputOptions')) return { DEFAULT_VIDEO_OUTPUT: {} };
    throw new Error(`Unexpected import: ${name}`);
  }).useTaskProcessing;
  function render(task = selected) {
    selected = task;
    for (let turn = 0; turn < 30; turn++) {
      index = 0; dirty = false; layout = []; effects = [];
      view = hook({ task: selected, onTaskRefresh, showSource, showTarget });
      layout.forEach(fn => fn()); effects.forEach(fn => fn());
      if (!dirty) return;
    }
    throw new Error('Hook did not settle');
  }
  async function settle() {
    for (let i = 0; i < 20; i++) { await Promise.resolve(); if (dirty) render(); }
  }
  function tick(delay) {
    const timer = [...timers].find(([, item]) => item.delay === delay);
    assert.ok(timer, `Missing ${delay}ms timer`);
    timers.delete(timer[0]); timer[1].fn();
  }
  function holdRefresh() {
    let release;
    refreshHold = { promise: new Promise(resolve => { release = resolve; }) };
    return release;
  }
  render();
  return {
    render, settle, requests, saves, refreshes, toasts, tick, holdRefresh,
    get view() { return view; }, get stateWrites() { return stateWrites; },
    changeLanguage() { t = key => `localized:${key}`; render(); },
    event: data => stream.callback(data),
    captureEventHandler: () => stream.callback,
    unmount: () => cells.forEach(cell => cell?.cleanup?.()),
    replayEffects() { cells.forEach(cell => { if (cell?.fn) { cell.cleanup?.(); cell.cleanup = cell.fn(); } }); },
  };
}
const task = (id, extra = {}) => ({
  task_id: id, status: 'transcribed', transcription_path: `${id}.json`,
  translations: { Chinese: `${id}-zh.json` }, target_lang: 'Chinese', last_process_route: 'dubbing', ...extra,
});
const activeB = () => task('B', { status: 'dubbing', pipeline_status: 'processing', pipeline_stage: 'pipeline_dubbing', progress_percent: 42 });
const snapshot = h => JSON.stringify(Object.fromEntries([
  'running', 'startPending', 'progress', 'currentStage', 'message', 'status', 'videoPlan', 'videoPlanLoading', 'videoPlanError',
].map(key => [key, h.view[key]])));
async function ready(taskData = task('A'), options) { const h = harness(taskData, options); await h.settle(); return h; }
test('manuscript publication refreshes subtitles before synthesis completes',async()=>{
 const h=await ready(task('A',{status:'pipeline_dubbing',pipeline_status:'processing',pipeline_stage:'pipeline_dubbing'}));
 const before=h.refreshes.length;
 h.event({status:'pipeline_dubbing',dubbing_manuscript_ready:true,pipeline_status:'processing',state_revision:30});
 await h.settle();
 assert.equal(h.refreshes.length,before+1);
 assert.equal(h.view.running,true);
});
test('reconnected snapshot refreshes newly published manuscript once without ready flag',async()=>{
 const h=await ready(task('A',{status:'pipeline_dubbing',pipeline_status:'processing',pipeline_stage:'pipeline_dubbing'}));
 const before=h.refreshes.length;
 const event={status:'dubbing',pipeline_status:'processing',state_revision:30,dubbing_manuscript_revisions:{Chinese:'new'}};
 h.event(event);await h.settle();h.event(event);await h.settle();
 assert.equal(h.refreshes.length,before+1);
 assert.equal(h.view.running,true);
});
async function reachPipeline(h) {
  const pending = h.view.run();
  await h.settle();
  h.requests.at(-1).respond({ encoder: 'test' }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/pipeline');
  return { pending, request: h.requests.at(-1) };
}

const startBaseline = () => task('A', { status: 'failed', pipeline_status: 'failed',
  pipeline_run_id: 'old-run', state_revision: 10 });
const authoritativeFinish = (terminal, extra = {}) => task('A', {
  status: terminal, pipeline_status: terminal, pipeline_stage: terminal,
  pipeline_run_id: 'new-run', state_revision: 12, progress_percent: terminal === 'completed' ? 100 : 42,
  message: `Backend ${terminal}`, failed_stage: terminal === 'failed' ? 'pipeline_rendering' : null,
  dubbing_status: terminal === 'completed' ? 'completed' : terminal,
  dubbing_target_lang: 'Chinese', dubbing_end_note_enabled: true,
  dubbing_audio_path: terminal === 'completed' ? '/static/output/a.wav' : null,
  dubbing_video_path: terminal === 'completed' ? '/static/output/a.mp4' : null,
  ...extra,
});

for (const terminal of ['completed', 'failed', 'cancelled']) {
  for (const arrival of ['before-response', 'after-response']) {
    for (const errorType of ['http', 'network']) test(`failed start reconciles new ${terminal} ${arrival} ${errorType}`, async () => {
      const h = await ready(startBaseline());
      const { pending, request } = await reachPipeline(h);
      const finish = authoritativeFinish(terminal);
      if (arrival === 'before-response') {
        h.render(finish); await h.settle();
        assert.equal(h.view.running, true, 'must stay locked before POST settles');
      }
      if (errorType === 'network') request.reject(new TypeError('Network response lost'));
      else request.respond({ detail: 'Start response unavailable' }, false, 502);
      await pending; await h.settle();
      if (arrival === 'after-response') { h.render(finish); await h.settle(); }
      assert.equal(h.view.status, terminal);
      assert.equal(h.view.running, false);
      assert.equal(h.view.progress, terminal === 'completed' ? 100 : 42);
      assert.equal(h.view.message, terminal === 'completed' ? 'allOutputsReady' : `Backend ${terminal}`);
      assert.equal(h.requests.filter(item => item.url === '/api/pipeline').length, 1);
      if (terminal === 'failed') {
        const retry = h.view.retryFailedStage(); await h.settle();
        h.requests.at(-1).respond({ plan: {} }); await h.settle();
        const body = JSON.parse(h.requests.at(-1).options.body);
        assert.equal(body.force_translate, false);
        assert.equal(body.force_dub, false, 'render failure must not regenerate speech');
        h.requests.at(-1).respond({ status: 'started' }); await retry;
      }
      h.unmount();
    });
  }
}

for (const [label, extra] of [
  ['same old run with newer metadata', { pipeline_run_id: 'old-run', state_revision: 99 }],
  ['older revision', { state_revision: 9 }],
  ['equal revision', { state_revision: 10 }],
  ['unknown run', { pipeline_run_id: null }],
  ['unknown revision', { state_revision: undefined }],
]) test(`failed start never adopts ${label}`, async () => {
  const h = await ready(startBaseline()), { pending, request } = await reachPipeline(h);
  request.respond({ detail: 'Start response unavailable' }, false, 502);
  await pending; await h.settle();
  h.render(authoritativeFinish('completed', extra)); await h.settle();
  assert.equal(h.view.status, 'failed');
  assert.equal(h.view.message, 'Start response unavailable');
  assert.equal(h.requests.filter(item => item.url === '/api/pipeline').length, 1);
  h.unmount();
});

test('failed start rejects a snapshot newer than baseline but older than latest event', async () => {
  const h = await ready(startBaseline()), { pending, request } = await reachPipeline(h);
  request.respond({ detail: 'Start response unavailable' }, false, 502);
  await pending; await h.settle();
  h.event(authoritativeFinish('failed', { state_revision: 20 })); await h.settle();
  h.render(authoritativeFinish('completed', { state_revision: 15 })); await h.settle();
  assert.equal(h.view.status, 'failed');
  assert.equal(h.view.message, 'Backend failed');
  h.render(authoritativeFinish('completed', { state_revision: 21 })); await h.settle();
  assert.equal(h.view.status, 'completed');
  h.unmount();
});

test('switching tasks discards an uncertain start reconciliation baseline', async () => {
  const h = await ready(startBaseline()), { pending, request } = await reachPipeline(h);
  request.reject(new TypeError('Network response lost')); await pending; await h.settle();
  h.render({ ...activeB(), pipeline_run_id: 'B-run', state_revision: 20 }); await h.settle();
  const before = snapshot(h);
  await h.settle(); assert.equal(snapshot(h), before);
  assert.equal(h.view.status, 'processing'); assert.equal(h.view.running, true);
  h.render(startBaseline()); await h.settle();
  h.render(authoritativeFinish('completed')); await h.settle();
  assert.equal(h.view.status, 'failed', 'returning to A must not reuse its discarded baseline');
  h.unmount();
});

test('a later preflight failure cannot adopt the previous uncertain start result', async () => {
  const h = await ready(startBaseline()), { pending, request } = await reachPipeline(h);
  request.respond({ detail: 'First response unavailable' }, false, 502);
  await pending; await h.settle();
  const next = h.view.run(); await h.settle();
  const plan = h.requests.at(-1);
  h.render(authoritativeFinish('completed')); await h.settle();
  plan.respond({ detail: 'New preflight invalid' }, false, 400);
  await next; await h.settle();
  assert.equal(h.view.status, 'failed');
  assert.equal(h.view.message, 'New preflight invalid');
  assert.equal(h.requests.filter(item => item.url === '/api/pipeline').length, 1);
  h.unmount();
});

test('saved request restores all workflow options before manual continuation', async () => {
  const saved = { route: 'dubbing', subtitle_format: 'ass', burn_subtitles: true,
    end_note_enabled: false, subtitle_content: 'bilingual', voice: 'voice-2', speed: 1.2,
    output_options: { policy: 'custom', codec: 'h264', resolution: '1080', bitrate_mbps: 8 },
    subtitle_style: { fontSize: 30 }, show_source: false, show_target: true };
  const h = await ready(task('A', { status: 'awaiting_dubbing_edit', pipeline_status: 'awaiting_dubbing_edit', workflow_options: saved }), { automaticVoices: false });
  h.requests[0].respond({ voices: [{ id: 'voice', language: 'zh' }, { id: 'voice-2', language: 'zh' }], tts_mode: 'edge' });
  await h.settle();
  for (const [key, value] of Object.entries({ route: 'dubbing', format: 'ass', burn: true,
    endNoteEnabled: false, subtitleContent: 'bilingual', voice: 'voice-2', speed: 1.2 })) assert.equal(h.view[key], value, key);
  assert.equal(JSON.stringify(h.view.videoOutput), JSON.stringify(saved.output_options));
  assert.equal(h.view.status, 'awaiting_dubbing_edit'); assert.equal(h.saves.length, 0);
  const { pending, request } = await reachPipeline(h);
  const body = JSON.parse(request.options.body);
  assert.equal(body.voice, 'voice-2'); assert.equal(body.speed, 1.2);
  assert.equal(body.subtitle_format, 'ass'); assert.equal(body.burn_subtitles, true);
  assert.equal(h.saves[0].body.subtitle_style.fontSize, 30);
  request.respond({ status: 'started' }); await pending;
});

test('dubbing burn content is independent of preview checkboxes', async () => {
  for (const [content, showSource, showTarget, expectedSource] of [
    ['translated', true, true, false],
    ['translated', false, false, false],
    ['bilingual', false, false, true],
  ]) {
    const h = await ready(task('A', { workflow_options: {
      route: 'dubbing', burn_subtitles: true, subtitle_content: content,
    } }), { showSource, showTarget });
    const { pending, request } = await reachPipeline(h);
    const body = JSON.parse(request.options.body);
    assert.equal(body.show_source, expectedSource);
    assert.equal(body.show_target, true);
    request.respond({ status: 'started' });
    await pending;
    h.unmount();
  }
});

test('switching tasks resets every option instead of leaking unsaved A choices', async () => {
  const h = await ready();
  h.view.setBurn(true); h.view.setFormat('ass'); h.view.setSubtitleContent('bilingual');
  h.view.setEndNoteEnabled(false); h.view.setVideoOutput({ policy: 'custom' }); h.render();
  const oldSetter = h.view.setBurn;
  h.render(task('B', { last_process_route: 'subtitles' })); await h.settle();
  oldSetter(true); await h.settle();
  assert.equal(h.view.route, 'subtitles'); assert.equal(h.view.burn, false);
  assert.equal(h.view.format, 'srt'); assert.equal(h.view.subtitleContent, 'translated');
  assert.equal(h.view.endNoteEnabled, true); assert.equal(h.view.videoOutput.policy, 'balanced');
});

test('same-task refresh and interface language cannot overwrite current form edits', async () => {
  const original = task('A', { workflow_options: { route: 'dubbing', subtitle_format: 'srt' } });
  const h = await ready(original);
  h.view.setRoute('subtitles'); h.view.setFormat('vtt'); h.view.setBurn(true); h.render();
  h.render({ ...original, state_revision: 30 }); h.changeLanguage(); await h.settle();
  assert.equal(h.view.route, 'subtitles'); assert.equal(h.view.format, 'vtt'); assert.equal(h.view.burn, true);
});

test('late initial task detail hydrates saved choices before any local edit', async () => {
  const h = await ready(task('A'));
  h.render(task('A', { workflow_options: { subtitle_format: 'vtt', burn_subtitles: true, subtitle_content: 'bilingual' } }));
  await h.settle();
  assert.equal(h.view.format, 'vtt'); assert.equal(h.view.burn, true); assert.equal(h.view.subtitleContent, 'bilingual');
});

test('saved legacy voice and speed restore, catalog reload keeps a manual compatible voice', async () => {
  const h = await ready(task('A', { dubbing_voice: 'second', dubbing_speed: 1.15 }), { automaticVoices: false });
  const catalog = { voices: [{ id: 'first', language: 'zh' }, { id: 'second', language: 'zh' }], tts_mode: 'edge' };
  h.requests[0].respond(catalog); await h.settle();
  assert.equal(h.view.voice, 'second'); assert.equal(h.view.speed, 1.15);
  h.view.setVoice('first'); h.render(); h.changeLanguage(); await h.settle();
  assert.equal(h.view.voice, 'first');
  h.requests.at(-1).respond(catalog); await h.settle(); assert.equal(h.view.voice, 'first');
  h.render(task('B')); await h.settle(); assert.equal(h.view.speed, 1);
});

test('subtitle request saves options before translation and stops on persistence failure', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles', translations: {} }), { automaticSave: false });
  h.view.setBurn(true); h.view.setFormat('ass'); h.view.setSubtitleContent('bilingual'); h.render();
  const pending = h.view.run(); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/workflow-options');
  assert.equal(h.saves[0].body.burn_subtitles, true); assert.equal(h.saves[0].body.subtitle_format, 'ass');
  assert.equal(h.saves[0].body.subtitle_content, 'bilingual');
  assert.equal(h.requests.some(item => item.url === '/api/translate'), false);
  h.requests.at(-1).respond({ detail: 'Cannot save' }, false); await pending; await h.settle();
  assert.equal(h.view.status, 'failed'); assert.equal(h.requests.length, 1);
});

test('late parameter save failure for A cannot affect B or its unsaved options', async () => {
  const h = await ready(task('A'), { automaticSave: false });
  const pending = h.view.run(); const request = h.requests.at(-1);
  h.render(task('B')); await h.settle(); h.view.setBurn(true); h.render(); const before = snapshot(h);
  request.respond({ detail: 'A failed to save' }, false); await pending; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.view.burn, true); assert.equal(h.toasts.length, 0);
});

test('late preflight failure cannot change B state, notification or startup lock', async () => {
  const h = await ready();
  const a = h.view.run(); await h.settle(); const preflightA = h.requests.at(-1);
  h.render(task('B')); await h.settle();
  assert.equal(h.view.startPending, false);
  const b = h.view.run(); await h.settle(); const preflightB = h.requests.at(-1);
  const before = snapshot(h);
  preflightA.respond({ detail: 'A invalid' }, false); await a; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
  const count = h.requests.length; await h.view.run(); assert.equal(h.requests.length, count);
  preflightB.respond({}, false); await b; await h.settle();
  assert.equal(h.view.status, 'failed'); assert.equal(h.toasts.length, 1);
});

test('submitted A preflight may finish A pipeline, never write to B or release its lock', async () => {
  const h = await ready();
  const a = h.view.run(); await h.settle(); const planA = h.requests.at(-1);
  h.render(task('B')); await h.settle();
  const b = h.view.run(); await h.settle(); const planB = h.requests.at(-1); const before = snapshot(h);
  planA.respond({ encoder: 'A' }); await h.settle();
  const postA = h.requests.at(-1);
  assert.equal(JSON.parse(postA.options.body).task_id, 'A');
  postA.respond({ status: 'started' }); await a; await h.settle();
  assert.equal(snapshot(h), before); assert.ok(h.refreshes.includes('A'));
  const count = h.requests.length; await h.view.run(); assert.equal(h.requests.length, count);
  planB.respond({ detail: 'B invalid' }, false); await b;
});

for (const status of [500, 409]) test(`late A pipeline ${status} does not change active B`, async () => {
  const h = await ready(), { pending, request } = await reachPipeline(h);
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  request.respond({ detail: status === 409 ? 'Pipeline already running' : 'A failed' }, false, status);
  await pending; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

test('A to B to A uses a fresh startup scope, old finally cannot unlock the new A start', async () => {
  const h = await ready();
  const old = h.view.run(); await h.settle(); const oldPlan = h.requests.at(-1);
  h.render(task('B')); await h.settle(); h.render(task('A')); await h.settle();
  const current = h.view.run(); await h.settle(); const newPlan = h.requests.at(-1);
  assert.notEqual(oldPlan, newPlan); const before = snapshot(h);
  oldPlan.respond({ detail: 'old A failed' }, false); await old; await h.settle();
  assert.equal(snapshot(h), before);
  const count = h.requests.length; await h.view.run(); assert.equal(h.requests.length, count);
  newPlan.respond({ detail: 'new A failed' }, false); await current; await h.settle();
  assert.equal(h.toasts.length, 1); assert.equal(h.toasts[0][0], 'new A failed');
});

for (const ok of [true, false]) test(`old subtitle translation/export ${ok ? 'success' : 'failure'} stays with A`, async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles', translations: {} }));
  const pending = h.view.run(); await h.settle(); const translate = h.requests.at(-1);
  assert.equal(translate.url, '/api/translate'); await h.settle();
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  translate.respond({ detail: 'translation failed' }, ok); await h.settle();
  // A newly generated translation pauses, even if its HTTP finishes after
  // selection moved to B. It must never auto-export or auto-approve.
  assert.equal(h.requests.filter(request => request.url === '/api/export').length, 0);
  await pending; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

for (const terminal of ['completed', 'failed', 'translation_failed', 'cancelled']) test(`restored subtitle workflow consumes ${terminal} snapshot`, async () => {
  const active = task('A', { status: 'burning', last_process_route: 'subtitles',
    last_burn_enabled: true, burn_status: 'processing', pipeline_status: null, state_revision: 1, progress_percent: 55 });
  const h = await ready(active);
  assert.equal(h.view.running, true);
  const finish = { status: terminal, burn_status: terminal === 'translation_failed' ? null : terminal,
    pipeline_status: null, state_revision: 2, progress_percent: terminal === 'completed' ? 100 : 55,
    failed_stage: terminal.includes('failed') ? 'burning' : null, message: terminal.includes('failed') ? 'Render failed' : terminal };
  h.event(finish);
  await h.settle();
  assert.equal(h.view.running, false);
  // Completion is only displayed after refreshed artifact metadata confirms
  // the render exists; the event alone must not fabricate output paths.
  h.render({ ...active, ...finish, burn_path: terminal === 'completed' ? '/static/output/new.mp4' : undefined }); await h.settle();
  assert.equal(h.view.status, terminal === 'translation_failed' ? 'failed' : terminal);
  assert.equal(h.view.progress, terminal === 'completed' ? 100 : 55);
  assert.equal(h.view.currentStage, terminal.includes('failed') ? 'render' : '');
  assert.deepEqual(h.refreshes, ['A']);
  assert.equal(h.requests.length, 0);
  h.unmount();
});

test('restored burn failure can retry rendering without retranslating', async () => {
  const h = await ready(task('A', { status: 'burning', last_process_route: 'subtitles',
    last_burn_enabled: true, burn_status: 'processing', pipeline_status: null, state_revision: 1 }));
  h.event({ status: 'failed', burn_status: 'failed', pipeline_status: null, failed_stage: 'burning',
    state_revision: 2, burn_error: 'Encoder failed', message: 'Encoder failed' }); await h.settle();
  assert.equal(h.view.message, 'Encoder failed');
  const pending = h.view.retryFailedStage(); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/video-plan');
  h.requests.at(-1).respond({ plan: {} }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/translation-review');
  h.requests.at(-1).respond({ approved: true }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/export'); h.requests.at(-1).respond({}); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/burn'); h.requests.at(-1).respond({ status: 'started' }); await h.settle();
  h.tick(900); await h.settle(); h.requests.at(-1).respond({ burn_status: 'completed' }); await pending;
  assert.equal(h.requests.some(r => r.url === '/api/translate' || r.url === '/api/pipeline'), false);
});

test('original-only subtitles export and burn without requiring a translation', async () => {
  const h = await ready(task('A', {
    translations: {}, translation_path: null,
    workflow_options: { route: 'subtitles', subtitle_content: 'original', burn_subtitles: true },
  }));
  const pending = h.view.run(); await h.settle();
  assert.equal(h.saves[0].body.subtitle_content, 'original');
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/video-plan');
  h.requests.at(-1).respond({ plan: {} }); await h.settle();
  const exported = h.requests.at(-1);
  assert.equal(exported.url, '/api/export');
  assert.equal(exported.options.body.get('mode'), 'original');
  exported.respond({}); await h.settle();
  const burn = h.requests.at(-1);
  assert.equal(burn.url, '/api/burn');
  const { show_source, show_target } = JSON.parse(burn.options.body);
  assert.deepEqual([show_source, show_target], [true, false]);
  burn.respond({ status: 'started' }); await h.settle();
  h.tick(900); await h.settle(); h.requests.at(-1).respond({ burn_status: 'completed' }); await pending;
});

test('subtitle terminal-looking snapshot cannot finish a still-active render', async () => {
  const h = await ready(task('A', { status: 'burning', last_process_route: 'subtitles',
    burn_status: 'processing', last_burn_enabled: true, pipeline_status: null, state_revision: 1 }));
  h.event({ status: 'completed', burn_status: 'processing', pipeline_status: null, state_revision: 2 }); await h.settle();
  assert.equal(h.view.running, true); assert.equal(h.refreshes.length, 0);
});

test('old completed snapshot during a local subtitle start cannot unlock it', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles', last_burn_enabled: true }));
  const pending = h.view.run(); await h.settle();
  h.event({ status: 'completed', pipeline_status: null, burn_status: 'completed' }); await h.settle();
  assert.equal(h.view.running, true);
  h.requests.at(-1).respond({ detail: 'Plan unavailable' }, false); await pending;
});

test('late restored burn completion cannot change the newly selected task', async () => {
  const h = await ready(task('A', { status: 'burning', last_process_route: 'subtitles', burn_status: 'processing', pipeline_status: null }));
  const oldHandler = h.captureEventHandler();
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  oldHandler({ status: 'completed', burn_status: 'completed', pipeline_status: null }); await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

test('subtitle burn previews the selected strategy without starting work', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles' }));
  h.view.setBurn(true); h.view.setVideoOutput({ policy: 'custom', codec: 'h264', resolution: '1080', bitrate_mbps: 7.5 }); h.render();
  h.tick(250); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/video-plan');
  const body = JSON.parse(h.requests.at(-1).options.body);
  assert.equal(body.output_options.bitrate_mbps, 7.5);
  assert.equal(body.burn_subtitles, true);
  assert.equal(h.saves.length, 0);
});

test('subtitle burn preflights and forwards choices to the standalone renderer', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles' }));
  const choices = { policy: 'custom', codec: 'h264', resolution: '1080', bitrate_mbps: 7.5 };
  h.view.setBurn(true); h.view.setVideoOutput(choices); h.render();
  const pending = h.view.run(); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/video-plan');
  assert.deepEqual(JSON.parse(h.requests.at(-1).options.body).output_options, choices);
  h.requests.at(-1).respond({ plan: { codec: 'h264' } }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/translation-review');
  h.requests.at(-1).respond({ approved: true }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/export'); h.requests.at(-1).respond({}); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/burn');
  assert.deepEqual(JSON.parse(h.requests.at(-1).options.body).output_options, choices);
  h.requests.at(-1).respond({ status: 'started' }); await h.settle();
  h.tick(900); await h.settle(); h.requests.at(-1).respond({ burn_status: 'completed' });
  await pending; await h.settle();
  assert.equal(h.view.running, false);
  assert.equal(h.requests.some(request => request.url === '/api/pipeline' || request.url === '/api/translate'), false);
});

test('unavailable burn plan stops before translation or export', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles', translations: {} }));
  h.view.setBurn(true); h.render();
  const pending = h.view.run(); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/video-plan');
  h.requests.at(-1).respond({ detail: 'Encoder unavailable' }, false); await pending; await h.settle();
  assert.equal(h.requests.length, 1);
  assert.equal(h.view.status, 'failed');
});

for (const burnStatus of ['completed', 'failed']) test(`old burn polling ${burnStatus} cannot alter B`, async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles' }));
  h.view.setBurn(true); h.render();
  const pending = h.view.run(); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/video-plan');
  h.requests.at(-1).respond({ plan: {} }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/tasks/A/translation-review');
  h.requests.at(-1).respond({ approved: true }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/export'); h.requests.at(-1).respond({}); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/burn');
  assert.equal(JSON.parse(h.requests.at(-1).options.body).task_id, 'A');
  h.requests.at(-1).respond({ status: 'started' }); await h.settle();
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  h.tick(900); await h.settle(); assert.equal(h.requests.at(-1).url, '/api/burn/A');
  h.requests.at(-1).respond({ burn_status: burnStatus, burn_error: 'A render failed' });
  await pending; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

for (const decision of ['approve', 'decline', 'error']) test(`late compression ${decision} cannot alter B`, async () => {
  const h = await ready(task('A', { pipeline_status: 'awaiting_compression' }));
  const pending = h.view.decideCompression(decision === 'approve'), request = h.requests.at(-1);
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  request.respond({ detail: 'A decision error' }, decision !== 'error'); await pending; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

test('late cancel failure does not notify B, current-task cancel failure still does', async () => {
  const h = await ready();
  const a = h.view.cancel(), requestA = h.requests.at(-1);
  h.render(activeB()); await h.settle();
  requestA.respond({}, false); await a; assert.equal(h.toasts.length, 0);
  const b = h.view.cancel(); h.requests.at(-1).respond({}, false); await b;
  assert.equal(h.toasts.length, 1);
});

test('completion notification waiting on refresh is suppressed after switching tasks', async () => {
  const h = await ready(task('A', { status: 'dubbing', pipeline_status: 'processing' }));
  const release = h.holdRefresh(); h.event({ status: 'completed', pipeline_status: 'completed' });
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  release(); await h.settle(); assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

test('unmount suppresses late state writes and notifications, old actions cannot restart', async () => {
  const h = await ready(), { pending, request } = await reachPipeline(h);
  const oldRun = h.view.run, oldCancel = h.view.cancel, oldDecision = h.view.decideCompression;
  h.unmount(); const writes = h.stateWrites;
  request.respond({ detail: 'late error' }, false); await pending;
  assert.equal(h.stateWrites, writes); assert.equal(h.toasts.length, 0);
  const count = h.requests.length;
  await oldRun(); await oldCancel(); await oldDecision(true);
  assert.equal(h.requests.length, count);
});

test('settings voice catalog response remains usable after a task switch', async () => {
  const h = await ready(task('A'), { automaticVoices: false });
  const catalog = h.requests.find(item => item.url === '/api/dubbing/voices');
  h.render(task('B')); await h.settle();
  catalog.respond({ voices: [{ id: 'voice-B', language: 'zh' }], tts_mode: 'qwen' }); await h.settle();
  assert.equal(h.view.voice, 'voice-B'); assert.equal(h.view.matchingVoices.length, 1);
});

test('effect cleanup/setup replay keeps current task scope active', async () => {
  const h = await ready(); h.replayEffects(); await h.settle();
  const pending = h.view.run(); await h.settle(); assert.ok(h.requests.at(-1).url.endsWith('/A/video-plan'));
  h.requests.at(-1).respond({ detail: 'current validation failed' }, false); await pending; await h.settle();
  assert.equal(h.view.status, 'failed'); assert.equal(h.toasts.length, 1);
});

test('language change during a pending start cannot restore old terminal state or unlock SSE', async () => {
  const h = await ready();
  const pending = h.view.run(); await h.settle(); const plan = h.requests.at(-1);
  h.changeLanguage(); await h.settle();
  assert.equal(h.view.startPending, true); assert.equal(h.view.running, true);
  const count = h.requests.length; await h.view.run(); assert.equal(h.requests.length, count);
  plan.respond({ detail: 'invalid output' }, false); await pending; await h.settle();
  assert.equal(h.view.startPending, false); assert.equal(h.view.status, 'failed');
});

test('cancel request and persisted worker cleanup keep UI locked until final cancellation', async () => {
  const h = await ready(activeB());
  const pending = h.view.cancel(), request = h.requests.at(-1); await h.settle();
  assert.equal(h.view.cancelPending, true);
  const count = h.requests.length; await h.view.cancel(); assert.equal(h.requests.length, count);
  const stopping = { ...activeB(), status: 'pipeline_cancelling', pipeline_status: 'cancelling', pipeline_cleanup_pending: true };
  h.event(stopping); h.render(stopping); await h.settle();
  assert.equal(h.view.status, 'cancelling'); assert.equal(h.view.running, true);
  assert.equal(h.view.cleanupWaiting, true); assert.equal(h.view.message, 'pipelineStopping');
  request.respond({ status: 'cancelling' }); await pending; await h.settle();
  assert.equal(h.view.running, true); assert.equal(h.view.cancelPending, false);
  const locked = h.requests.length; await h.view.run(); await h.view.cancel(); assert.equal(h.requests.length, locked);
  h.event({ ...stopping, status: 'cancelled', pipeline_status: 'cancelled', pipeline_cleanup_pending: false });
  h.render({ ...stopping, status: 'cancelled', pipeline_status: 'cancelled', pipeline_cleanup_pending: false }); await h.settle();
  assert.equal(h.view.running, false); assert.equal(h.view.cleanupWaiting, false);
});

test('reloading a pending cleanup restores stopping status without any HTTP start', async () => {
  const h = await ready(task('A', { pipeline_status: 'cancelling', pipeline_cleanup_pending: true, progress_percent: 57, cancelled_stage: 'pipeline_rendering' }));
  assert.equal(h.view.status, 'cancelling'); assert.equal(h.view.progress, 57);
  assert.equal(h.view.running, true); assert.equal(h.view.currentStage, 'render');
  assert.equal(h.requests.length, 0);
});

test('language change cannot restore older props over a live cancellation', async () => {
  const h = await ready({ ...activeB(), state_revision: 10 });
  h.event({ ...activeB(), state_revision: 11, status: 'pipeline_cancelling', pipeline_status: 'cancelling', pipeline_cleanup_pending: true });
  await h.settle(); h.changeLanguage(); await h.settle();
  assert.equal(h.view.status, 'cancelling'); assert.equal(h.view.cleanupWaiting, true);
  assert.equal(h.view.running, true);
});

test('language change preserves newer same-stage live progress', async () => {
  const h = await ready({ ...activeB(), state_revision: 10 });
  h.event({ ...activeB(), state_revision: 11, progress: 83 }); await h.settle();
  h.changeLanguage(); await h.settle();
  assert.equal(h.view.progress, 83); assert.equal(h.view.running, true);
});

test('dubbing completion event marks Dub done before Render starts', async () => {
  const h = await ready(activeB());
  h.event({
    status: 'dubbing_completed', pipeline_status: 'processing', pipeline_stage: 'pipeline_dubbing',
    dubbing_status: 'completed', dubbing_target_lang: 'Chinese', progress_percent: 100,
    dubbing_audio_path: '/static/output/dub.wav',
    dubbing_raw_video_path: '/static/output/raw.mp4',
    dubbing_video_path: '/static/output/raw.mp4',
  });
  await h.settle();
  assert.equal(h.view.currentStage, '');
  assert.equal(h.view.completedStages.includes('dub'), true);
  h.changeLanguage();
  await h.settle();
  assert.equal(h.view.completedStages.includes('dub'), true);
});

test('a new Dub stage clears the previous live completion evidence', async () => {
  const h = await ready(activeB());
  h.event({
    status: 'dubbing_completed', pipeline_status: 'processing', pipeline_stage: 'pipeline_dubbing',
    dubbing_status: 'completed', dubbing_target_lang: 'Chinese', progress_percent: 100,
    dubbing_audio_path: '/static/output/dub.wav', dubbing_video_path: '/static/output/raw.mp4',
  });
  await h.settle();
  h.event({
    status: 'pipeline_dubbing', pipeline_status: 'processing', pipeline_stage: 'pipeline_dubbing',
    dubbing_status: 'processing', progress_percent: 0,
  });
  await h.settle();
  assert.equal(h.view.currentStage, 'dub');
  assert.equal(h.view.completedStages.includes('dub'), false);
});

test('newer authoritative run can replace an old stopping display', async () => {
  const stopping = { ...activeB(), state_revision: 11, pipeline_status: 'cancelling', pipeline_cleanup_pending: true };
  const h = await ready(stopping);
  const next = { ...activeB(), state_revision: 12, pipeline_run_id: 'new', pipeline_cleanup_pending: false };
  h.event(next); h.render(next); await h.settle();
  assert.equal(h.view.status, 'processing'); assert.equal(h.view.cleanupWaiting, false);
  assert.equal(h.view.running, true);
});

const reviewTask = (extra = {}) => task('A', {
  last_process_route: 'subtitles', status: 'awaiting_review', pipeline_status: 'awaiting_review', state_revision: 10,
  translation_reviews: { Chinese: { review_id: 'review-1', status: 'pending' } }, ...extra,
});

test('reload restores review waiting without approving, exporting or starting a pipeline', async () => {
  const h = await ready(reviewTask());
  assert.equal(h.view.status, 'awaiting_review'); assert.equal(h.view.running, false);
  assert.equal(h.view.message, 'translationReviewRequired'); assert.equal(h.view.currentStage, '');
  assert.deepEqual([...h.view.completedStages], ['transcribe', 'translate']);
  assert.equal(h.requests.length, 0);
  h.changeLanguage(); await h.settle();
  assert.equal(h.view.status, 'awaiting_review'); assert.equal(h.requests.length, 0);
});

test('new subtitle translation pauses without export or success notification', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles', translations: {} }));
  const pending = h.view.run();
  await h.settle();
  h.requests.at(-1).respond({ review_required: true, review: { review_id: 'fresh' }, state_revision: 15 });
  await pending; await h.settle();
  assert.equal(h.view.status, 'awaiting_review'); assert.equal(h.view.running, false);
  assert.equal(h.requests.length, 1); assert.equal(h.toasts.length, 0);
});

test('continue uses the current review token and cannot double submit or retranslate', async () => {
  const h = await ready(reviewTask());
  const pending = h.view.run(); await h.settle();
  const request = h.requests.at(-1);
  assert.equal(request.url, '/api/tasks/A/translation-review');
  assert.equal(JSON.parse(request.options.body).review_id, 'review-1');
  await h.view.run(); assert.equal(h.requests.length, 1);
  request.respond({ approved: true }); await h.settle();
  assert.equal(h.requests.at(-1).url, '/api/export');
  assert.equal(h.requests.at(-1).options.body.get('document_context'), 'translation');
  assert.equal(h.requests.at(-1).options.body.get('target_lang'), 'Chinese');
  h.requests.at(-1).respond({}); await pending; await h.settle();
  assert.equal(h.view.status, 'completed');
  assert.equal(h.requests.some(request => request.url === '/api/translate'), false);
});

test('edited review props replace the token before continuing', async () => {
  const h = await ready(reviewTask());
  h.render(reviewTask({ state_revision: 12, translation_reviews: { Chinese: { review_id: 'edited', status: 'pending' } } }));
  await h.settle();
  const pending = h.view.run();
  await h.settle();
  assert.equal(JSON.parse(h.requests.at(-1).options.body).review_id, 'edited');
  h.requests.at(-1).respond({ detail: 'changed again' }, false, 409);
  await pending; await h.settle();
  assert.equal(h.requests.some(request => request.url === '/api/export'), false);
});

test('preparing a legacy cached translation does not silently approve it', async () => {
  const h = await ready(task('A', { last_process_route: 'subtitles' }));
  const pending = h.view.run();
  await h.settle();
  assert.equal(JSON.parse(h.requests.at(-1).options.body).review_id, null);
  h.requests.at(-1).respond({ approved: false, review: { review_id: 'legacy' } });
  await pending; await h.settle();
  assert.equal(h.view.status, 'awaiting_review'); assert.equal(h.requests.length, 1);
});

test('dubbing review event stops processing and next click sends the newest live token', async () => {
  const h = await ready(reviewTask({ last_process_route: 'dubbing', state_revision: 10 }));
  // Simulate the response of a newer generation before its HTTP detail refresh.
  h.event({ status: 'awaiting_review', pipeline_status: 'awaiting_review', state_revision: 20,
    translation_reviews: { Chinese: { review_id: 'live-review', status: 'pending' } } });
  await h.settle();
  assert.equal(h.view.running, false); assert.equal(h.view.status, 'awaiting_review');
  const { pending, request } = await reachPipeline(h);
  assert.equal(JSON.parse(request.options.body).review_id, 'live-review');
  request.respond({ status: 'started' }); await pending; await h.settle();
  assert.equal(h.view.running, true);
});

test('retranslation does not approve the previous token', async () => {
  const h = await ready(reviewTask({ last_process_route: 'dubbing' }));
  const pending = h.view.run({ forceTranslate: true, forceDub: true });
  await h.settle();
  h.requests.at(-1).respond({ encoder: 'test' }); await h.settle();
  const body = JSON.parse(h.requests.at(-1).options.body);
  assert.equal(body.force_translate, true); assert.equal(body.review_id, null);
  h.requests.at(-1).respond({ status: 'started' }); await pending;
});

test('late review failure for A cannot change B or show B an error', async () => {
  const h = await ready(reviewTask());
  const pending = h.view.run(); await h.settle();
  const request = h.requests.at(-1);
  h.render(activeB()); await h.settle(); const before = snapshot(h);
  request.respond({ detail: 'old A changed' }, false, 409); await pending; await h.settle();
  assert.equal(snapshot(h), before); assert.equal(h.toasts.length, 0);
});

const manualTask = (extra = {}) => task('A', {
  status: 'awaiting_dubbing_edit', pipeline_status: 'awaiting_dubbing_edit', dubbing_status: 'awaiting_edit',
  compression_attempts: 2, state_revision: 20,
  dubbing_review: { status: 'required', target_lang: 'Chinese', rows: [3, 4], issues: [] }, ...extra,
});

test('manual dubbing recovery restores idle and continues without another LLM round', async () => {
  const h = await ready(manualTask());
  assert.equal(h.view.status, 'awaiting_dubbing_edit'); assert.equal(h.view.running, false);
  assert.equal(h.view.message, 'dubbingManualEditRequired'); assert.equal(h.requests.length, 0);
  const { pending, request } = await reachPipeline(h);
  const body = JSON.parse(request.options.body);
  assert.equal(body.force_translate, false); assert.equal(body.review_id, null);
  request.respond({ status: 'started' }); await pending; await h.settle();
  assert.equal(h.view.running, true);
});

test('live manual wait beats old processing props and survives a language change', async () => {
  const h = await ready(activeB());
  h.event({ status: 'awaiting_dubbing_edit', pipeline_status: 'awaiting_dubbing_edit',
    state_revision: 21, dubbing_review: manualTask().dubbing_review });
  await h.settle();
  assert.equal(h.view.status, 'awaiting_dubbing_edit'); assert.equal(h.view.running, false);
  h.changeLanguage(); await h.settle();
  assert.equal(h.view.status, 'awaiting_dubbing_edit'); assert.equal(h.requests.length, 0);
});

test('manual edits still pass through current-version subtitle confirmation', async () => {
  const h = await ready(manualTask());
  h.render(manualTask({ status: 'awaiting_review', pipeline_status: 'awaiting_review', state_revision: 22,
    translation_reviews: { Chinese: { review_id: 'manually-edited', status: 'pending' } } }));
  await h.settle();
  assert.equal(h.view.status, 'awaiting_review');
  const { pending, request } = await reachPipeline(h);
  const body = JSON.parse(request.options.body);
  assert.equal(body.review_id, 'manually-edited'); assert.equal(body.force_translate, false);
  request.respond({ status: 'started' }); await pending;
});

test('subtitle completion cannot hide unresolved dubbing edits after switching routes', async () => {
  const h = await ready(manualTask({ status: 'completed', pipeline_status: null, last_process_route: 'subtitles' }));
  assert.equal(h.view.status, 'completed');
  h.view.setRoute('dubbing'); h.render();
  assert.equal(h.view.status, 'awaiting_dubbing_edit');
  assert.equal(h.view.message, 'dubbingManualEditRequired');
});

test('retained timing marks do not mask a real provider failure', async () => {
  const h = await ready(manualTask({ status: 'failed', pipeline_status: 'failed', message: 'provider offline' }));
  assert.equal(h.view.status, 'failed'); assert.equal(h.view.message, 'provider offline');
});

test('successful timing remeasurement refreshes marks before the video is complete', async () => {
  const h = await ready(manualTask({ status: 'dubbing', pipeline_status: 'processing', pipeline_stage: 'pipeline_dubbing' }));
  h.event({ status: 'dubbing', pipeline_status: 'processing', message: 'muxing', progress: 90, dubbing_review: null });
  await h.settle();
  assert.equal(h.view.running, true); assert.ok(h.refreshes.length > 0);
  assert.equal(h.toasts.length, 0);
});

test('dubbing row links use source mappings, filter absent rows and separate languages', () => {
  const bundled = esbuild.buildSync({ entryPoints: [path.resolve(__dirname, '../app/frontend/src/utils/dubbingReview.js')],
    bundle: true, platform: 'node', format: 'cjs', write: false }).outputFiles[0].text;
  const mod = { exports: {} }; vm.runInNewContext(bundled, { module: mod, exports: mod.exports });
  const review = { status: 'required', target_lang: 'Chinese', rows: [7, 6, 999, -1, true, 6],
    issues: [{ group_index: 1000, segment_indices: [5, 6, 888, -1], raw_seconds: 10, fit_seconds: 6.25,
      available_seconds: 3, excess_seconds: 3.25 }, { segment_indices: 'not an array' }, null] };
  const { dubbingReviewView, dubbingIssueMessage } = mod.exports;
  const result = dubbingReviewView(review, 'Chinese', 9);
  assert.deepEqual([...result.rows], [6, 7]); assert.equal(result.issues.length, 1);
  assert.deepEqual([...result.issues[0].rows], [6, 7]); assert.equal(result.issues[0].measured, true);
  assert.equal(dubbingReviewView(review, 'Japanese', 9).active, false);
  assert.equal(dubbingReviewView(null, 'Chinese', 9).active, false);
  assert.equal(dubbingReviewView(review, 'Chinese', 0).rows.length, 0);
  assert.equal(dubbingIssueMessage(result.issues[0], '{fit_seconds}/{available_seconds}/{excess_seconds}'), '6.25/3.00/3.25');
  const invalid = dubbingReviewView({ ...review, issues: [{ segment_indices: [5], raw_seconds: NaN }] }, 'Chinese', 9);
  assert.equal(invalid.issues[0].measured, false);
});

test('artifact snapshots refresh unchanged manuscripts when audio and mux identities change',async()=>{
 const h=await ready(task('A',{status:'pipeline_dubbing',pipeline_status:'processing',pipeline_stage:'pipeline_dubbing'}));
 const before=h.refreshes.length;
 const event={status:'dubbing',pipeline_status:'processing',state_revision:30,dubbing_artifact_revisions:{Chinese:'new-audio'}};
 h.event(event);await h.settle();h.event(event);await h.settle();
 assert.equal(h.refreshes.length,before+1);assert.equal(h.view.running,true);
 h.event({...event,state_revision:31,status:'pipeline_rendering',dubbing_artifact_revisions:{Chinese:'new-mux'}});await h.settle();assert.equal(h.refreshes.length,before+2);
});

test('switching to subtitles hides pending dubbing actions without clearing them', async () => {
  for (const status of ['awaiting_dubbing_edit', 'awaiting_compression']) {
    const h = await ready(manualTask({ status, pipeline_status:status }));
    h.view.setRoute('subtitles'); h.render();
    assert.equal(h.view.status, 'ready');
    assert.equal(h.view.currentStage, '');
    assert.equal(h.view.message, 'readyToProcess');
    h.view.setRoute('dubbing'); h.render();
    assert.equal(h.view.status, status);
  }
});
