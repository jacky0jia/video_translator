import test from 'node:test';
import assert from 'node:assert/strict';
import { completedStageIds } from '../app/frontend/src/hooks/taskProcessingState.js';
import { dubbingIssueMessage } from '../app/frontend/src/utils/dubbingReview.js';

const boundDocument={path:'/script.json',audio_id:'audio-one',speech:'spoken',audio_speech:'spoken',nominal:'times',audio_nominal:'times',audio_path:'/audio.wav',raw_video_path:'/raw.mp4',video_path:'/raw.mp4'};
test('render failure preserves completed bound dubbing without completing render',()=>{
 const task={status:'failed',failed_stage:'pipeline_rendering',burn_status:'failed',dubbing_status:'failed',dubbing_burn_subtitles:true,dubbing_video_path:'/raw.mp4',dubbing_documents:{Chinese:boundDocument}};
 assert.deepEqual(completedStageIds(task,'Chinese','dubbing'),['translate','dub']);
 assert.deepEqual(completedStageIds(task,'Japanese','dubbing'),[]);
});
test('current burned dubbing video completes render while original burn cannot substitute',()=>{
 const task={burn_status:'completed',burn_path:'/original-burn.mp4',dubbing_documents:{Chinese:boundDocument}};
 assert.deepEqual(completedStageIds(task,'Chinese','dubbing'),['translate','dub']);
 assert.deepEqual(completedStageIds(task,'Japanese','dubbing'),[]);
 const rendered={...task,dubbing_documents:{Chinese:{...boundDocument,video_path:'/dub-burn.mp4'}}};
 assert.deepEqual(completedStageIds(rendered,'Chinese','dubbing'),['translate','dub','render']);
 assert.deepEqual(completedStageIds({...rendered,output_availability:{'/dub-burn.mp4':false}},'Chinese','dubbing'),['translate','dub']);
 assert.ok(completedStageIds(task,'Chinese','subtitles').includes('render'));
});
test('legacy success cannot override stale or incomplete bound dubbing',()=>{
 const task={dubbing_status:'completed',dubbing_target_lang:'Chinese',dubbing_audio_path:'/legacy.wav',dubbing_video_path:'/legacy.mp4'};
 for(const change of [{audio_speech:'old'},{audio_nominal:'old'},{audio_id:null},{audio_path:null},{raw_video_path:null,video_path:null}]){
  assert.deepEqual(completedStageIds({...task,dubbing_documents:{Chinese:{...boundDocument,...change}}},'Chinese','dubbing'),['translate']);
 }
 assert.deepEqual(completedStageIds({...task,dubbing_documents:{Chinese:boundDocument},output_availability:{'/audio.wav':false}},'Chinese','dubbing'),['translate']);
});
test('schedule measurements distinguish original window from remaining time and queued delay',()=>{
 assert.equal(dubbingIssueMessage({nominal_available_seconds:2.8,delay_seconds:4.2,available_seconds:0},'{nominal_available_seconds}/{delay_seconds}/{available_seconds}'),'2.80/4.20/0.00');
});

test('source manuscript completes dubbing translation without inventing original subtitle translation',()=>{
 const task={transcription_path:'source.json',dubbing_documents:{Chinese:{path:'/script.json',origin:'source_utterances',revision:'one'}}};
 assert.deepEqual(completedStageIds(task,'Chinese','dubbing'),['transcribe','translate']);
 assert.deepEqual(completedStageIds(task,'Chinese','subtitles'),['transcribe']);
 assert.deepEqual(completedStageIds(task,'Japanese','dubbing'),['transcribe']);
 assert.deepEqual(completedStageIds({...task,dubbing_documents:{Chinese:{revision:'one'}}},'Chinese','dubbing'),['transcribe']);
});

test('original translation alone cannot complete a new dubbing translation',()=>{
 const task={transcription_path:'source.json',translations:{Chinese:'/original.json'}};
 assert.deepEqual(completedStageIds(task,'Chinese','dubbing'),['transcribe']);
 assert.deepEqual(completedStageIds(task,'Chinese','subtitles'),['transcribe','translate']);
});
