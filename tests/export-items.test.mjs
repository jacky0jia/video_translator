import test from 'node:test';
import assert from 'node:assert/strict';
import { exportItems } from '../app/frontend/src/utils/exportItems.js';
const t=key=>key;
test('owned dubbing export does not also appear as legacy original subtitle',()=>{
 const path='/static/output/spoken%20words.srt';
 const task={subtitle_outputs:{srt:path},dubbing_documents:{Chinese:{revision:'a',audio_id:'id',speech:'s',nominal:'n',audio_speech:'s',audio_nominal:'n',exports_revision:'a',subtitle_outputs:{srt:path}}},output_availability:{[path]:true}};
 const items=exportItems(task,t);
 assert.equal(items.length,1);assert.match(items[0].label,/dubbingDocument/);assert.equal(items[0].available,true);
});
test('original and dubbing files remain distinct, availability counts only available unique files',()=>{
 const task={translation_subtitle_outputs:{Chinese:{srt:'/static/output/original.srt'},English:{srt:'/static/output/original.srt'}},dubbing_documents:{Chinese:{revision:'a',audio_id:'id',speech:'s',nominal:'n',audio_speech:'s',audio_nominal:'n',exports_revision:'a',subtitle_outputs:{srt:'/static/output/dub.srt'}}},output_availability:{'/static/output/original.srt':false,'/static/output/dub.srt':true}};
 const items=exportItems(task,t);assert.equal(items.length,2);assert.equal(items.filter(i=>i.available===true).length,1);assert.equal(new Set(items.map(i=>i.key)).size,2);
});
test('legacy standalone subtitle survives without independent owner',()=>{
 const items=exportItems({subtitle_outputs:{srt:'/static/output/old.srt'}},t);
 assert.equal(items.length,1);assert.equal(items[0].label,'translationDocument');assert.equal(items[0].available,undefined);
});

test('stale existing exports are not classified as missing files',()=>{
 const path='/static/output/old.wav';
 const task={dubbing_documents:{Chinese:{audio_id:'old',speech:'new',audio_speech:null,audio_path:path}},output_availability:{[path]:true}};
 const [item]=exportItems(task,t);assert.equal(item.available,false);assert.equal(item.physicalAvailable,true);assert.equal(item.unavailableReason,'documentOutputStale');
 const [missing]=exportItems({...task,output_availability:{[path]:false}},t);assert.equal(missing.unavailableReason,'outputFileUnavailable');
});
