import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { localizedTaskMessage, stageProgressForEvent } from '../app/frontend/src/hooks/taskProcessingState.js';
import { translations } from '../app/frontend/src/i18n/translations.js';

const en = key => translations.en[key] || key;

test('source-codec rendering and CPU fallback messages are localized', () => {
  const event = { status: 'burning', pipeline_stage: 'pipeline_rendering', video_codec: 'AV1', message: 'software_encoding' };
  assert.equal(localizedTaskMessage(event, en), 'Rendering AV1 on CPU; this may take longer...');
  const zh = key => translations.zh[key] || key;
  assert.equal(localizedTaskMessage(event, zh), '正在使用 CPU 渲染 AV1，可能需要较长时间...');
  assert.equal(localizedTaskMessage({ ...event, message: 'source_codec_encoding' }, en), 'Rendering AV1 video...');
});

test('current-stage progress follows dubbing and rendering events', () => {
  assert.equal(stageProgressForEvent({ status: 'pipeline_dubbing', progress_percent: 75 }), 0);
  assert.equal(stageProgressForEvent({ status: 'dubbing', message: '正在合成语音 38/112...', progress: 27 }), 27);
  assert.equal(stageProgressForEvent({ status: 'dubbing', message: '正在合成语音 70/112...', progress: 45 }, 27), 45);
  // Standalone workers publish stage progress in progress_percent; pipeline_*
  // events above still carry overall milestones and must reset the stage.
  assert.equal(stageProgressForEvent({ status: 'dubbing', progress_percent: 75 }, 45), 75);
  assert.equal(stageProgressForEvent({ status: 'dubbing', progress: 0, progress_percent: 75 }, 45), 0);
  assert.equal(stageProgressForEvent({ status: 'dubbing' }, 45), 45);
  assert.equal(stageProgressForEvent({ status: 'pipeline_rendering', progress_percent: 90 }, 100), 0);
  assert.equal(stageProgressForEvent({ status: 'burning', progress: 68 }), 68);
  assert.equal(stageProgressForEvent({ status: 'translating', progress_percent: 51 }), 51);
  assert.equal(stageProgressForEvent({ status: 'completed', progress_percent: 100 }), 100);
});

test('live speech and translation progress localize in English', () => {
  assert.equal(localizedTaskMessage({ status: 'dubbing', message: '正在合成语音 3/16' }, en), 'Synthesizing speech 3/16...');
  assert.equal(localizedTaskMessage({ status: 'dubbing', message: '正在对齐时间轴' }, en), 'Aligning the audio timeline...');
  assert.equal(localizedTaskMessage({ status: 'translating', message: '3/16' }, en), 'Translating batch 3/16...');
  assert.equal(localizedTaskMessage({ status: 'pipeline_rendering', pipeline_stage: 'pipeline_rendering' }, en), en('pipeline_rendering'));
});

test('color controls use borderless inner swatches', () => {
  const controls = readFileSync(new URL('../app/frontend/src/components/SubtitleStyleControls.jsx', import.meta.url), 'utf8');
  const styles = readFileSync(new URL('../app/frontend/src/index.css', import.meta.url), 'utf8');
  assert.equal((controls.match(/className="app-color-swatch cursor-pointer"/g) || []).length, 2);
  assert.match(styles, /\.app-color-swatch::-webkit-color-swatch\s*\{[^}]*border:\s*0/);
});

test('route-specific stage overview appears before current-stage progress', () => {
  const panel = readFileSync(new URL('../app/frontend/src/components/ProcessPanel.jsx', import.meta.url), 'utf8');
  const status = panel.slice(panel.indexOf('function ProcessingStatus'), panel.indexOf('export default function ProcessPanel'));
  assert.ok(status.includes("requiredStages.includes('dub') ? PROCESS_STAGES : PROCESS_STAGES.filter(value => value !== 'dub')"));
  assert.ok(status.indexOf('stages.map') >= 0 && status.indexOf('stages.map') < status.indexOf('role="progressbar"'));
  assert.ok(status.includes("stages.length === 4 ? 'grid-cols-4' : 'grid-cols-3'"));
  assert.match(status, /<div className="px-1">\s*<div className="mb-2 flex items-start/);
});
